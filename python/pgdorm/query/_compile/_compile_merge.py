"""Canonical PostgreSQL 17/18/19 `MERGE INTO` SQL compiler."""

from collections.abc import Callable, Mapping, Sequence

from pgdorm.model import ColBase, ExprBase, QueryBuildError
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Merge,
    MergeWhenClause,
    ReadQuery,
    RecursiveCte,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import UnsafeDmlError
from pgdorm.query._compile._compile_dml import (
    _apply_col_decorator,
    _extract_row_dict,
    _updated_at_stamp_col,
    _validate_unnest_elem,
)
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._writer import SqlWriter, indent_sql


def merge_alias_map(mrg: Merge[object, object]) -> dict[str, str]:
    """Return `{relation_name: 't'|'s'}` alias remap for `MERGE` expressions & `RETURNING`."""
    tname = str(getattr(mrg.table, "__pg_table__", mrg.table.__name__.lower()))
    remap: dict[str, str] = {tname: "t"}
    src = mrg.source
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        remap[src.name] = "s"
    elif is_concrete_table(src):
        sname = source_alias_name(src)
        if sname != tname:
            remap[sname] = "s"
    elif isinstance(src, ReadQuery):
        inner_src = getattr(src, "source", None)
        if inner_src is not None and is_concrete_table(inner_src):
            sname = source_alias_name(inner_src)
            if sname != tname:
                remap[sname] = "s"
    return remap


def compile_merge_body(
    writer: SqlWriter,
    mrg: Merge[object, object],
    render_any_stmt: Callable[[SqlWriter, object, bool], str],
) -> str:
    """Render `MERGE INTO target AS t USING ... AS s ON ... WHEN ...`."""
    if mrg.source is None and not mrg.source_rows:
        raise QueryBuildError("Merge statement requires .using(...) or .using_rows(...)")
    if not mrg.on_never_flag and not mrg.on_pairs and mrg.on_pred is None:
        raise QueryBuildError("Merge statement requires .on(...) or .on_never()")
    if not mrg.when_clauses:
        raise QueryBuildError("Merge statement requires at least one WHEN clause")
    _check_merge_by_source_safety(mrg)
    tbl_sql = writer.format_table_ref(mrg.table)
    using_sql, source_cols = _render_merge_using(writer, mrg, render_any_stmt)
    remap = merge_alias_map(mrg)
    prev_qual = writer.qualify_cols
    prev_remap = dict(writer.alias_remap)
    writer.qualify_cols = True
    writer.alias_remap.update(remap)
    try:
        if mrg.on_never_flag:
            on_sql = "ON FALSE"
        else:
            if mrg.on_pred is not None:
                on_parts = [writer.render_expr(mrg.on_pred, parent_prec=20)]
            else:
                on_parts = [f"t.{quote_ident(tc)} = s.{quote_ident(sc)}" for tc, sc in mrg.on_pairs]
            unfiltered = getattr(mrg, "unfiltered_reason", None) is not None
            if (sti_t := sti_discriminator_predicate(mrg.table)) is not None:
                on_parts.append(writer.render_expr(sti_t, parent_prec=20))
            if (df_t := default_filter_predicate(mrg.table, unfiltered=unfiltered)) is not None:
                on_parts.append(writer.render_expr(df_t, parent_prec=20))
            on_sql = f"ON {' AND '.join(on_parts)}"
        lines = [f"MERGE INTO {tbl_sql} AS t", f"USING {using_sql}", on_sql]
        for clause in mrg.when_clauses:
            lines.append(_render_merge_when(writer, mrg, clause, source_cols))
        return "\n".join(lines)
    finally:
        writer.qualify_cols = prev_qual
        writer.alias_remap = prev_remap


def _check_merge_by_source_safety(mrg: Merge[object, object]) -> None:
    if getattr(mrg, "allow_full_table_reason", None) is not None:
        return
    for clause in mrg.when_clauses:
        if clause.match_kind == "not_matched_by_source" and clause.condition is None:
            if clause.action == "delete":
                raise UnsafeDmlError(
                    "Unconditional WHEN NOT MATCHED BY SOURCE DELETE requires where= "
                    "or .allow_full_table(reason=...)"
                )
            if clause.action == "update":
                raise UnsafeDmlError(
                    "Unconditional WHEN NOT MATCHED BY SOURCE UPDATE requires where= "
                    "or .allow_full_table(reason=...)"
                )


def _render_merge_using(
    writer: SqlWriter,
    mrg: Merge[object, object],
    render_any_stmt: Callable[[SqlWriter, object, bool], str],
) -> tuple[str, tuple[str, ...]]:
    if mrg.source_rows:
        return _render_merge_using_rows(writer, mrg)
    src = mrg.source
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return f"{quote_ident(src.name)} AS s", tuple(src._projected_cols.keys())
    if is_concrete_table(src):
        tbl = unwrap_table_cls(src)
        cols = tuple(getattr(tbl, "__pg_columns__", {}).keys())
        sti_p = sti_discriminator_predicate(src)  # ty: ignore[invalid-argument-type]
        df_p = default_filter_predicate(src, unfiltered=False)  # ty: ignore[invalid-argument-type]
        preds = [p for p in (sti_p, df_p) if p is not None]
        if preds:
            col_sql = ", ".join(quote_ident(c) for c in cols)
            tbl_ref = writer.format_table_ref(src)  # ty: ignore[invalid-argument-type]
            where_sql = " AND ".join(writer.render_expr(p) for p in preds)
            return f"(\nSELECT {col_sql}\nFROM {tbl_ref}\nWHERE {where_sql}\n) AS s", cols
        return f"{writer.format_table_ref(src)} AS s", cols  # ty: ignore[invalid-argument-type]
    assert isinstance(src, ReadQuery)
    sub_sql = render_any_stmt(writer, src, False)
    from pgdorm.query._ast import infer_projected_cols  # noqa: PLC0415

    cols = tuple(infer_projected_cols(src).keys())
    return f"(\n{indent_sql(sub_sql)}\n) AS s", cols


def _collect_merge_col_arrays(
    tname: str,
    cname: str,
    col: ColBase,
    extracted: Sequence[tuple[dict[str, object], set[str]]],
) -> tuple[list[object], list[bool], bool]:
    sparse_missing = any(cname not in d for d, _ in extracted)
    arr_vals: list[object] = []
    flags: list[bool] = []
    for r_idx, (d, _) in enumerate(extracted):
        if cname in d:
            arr_vals.append(_apply_col_decorator(col, d[cname]))
            flags.append(True)
        else:
            default = getattr(col, "default", None)
            arr_vals.append(None if default is None else default)
            flags.append(False)
        _validate_unnest_elem(tname, col, arr_vals[-1], row_idx=r_idx)
    return arr_vals, flags, sparse_missing


def _render_merge_using_values(
    writer: SqlWriter,
    tname: str,
    t_cols: Mapping[str, ColBase],
    col_names: list[str],
    extracted: list[tuple[dict[str, object], set[str]]],
) -> tuple[str, tuple[str, ...]]:
    row_tuples: list[str] = []
    for r_idx, (d, _) in enumerate(extracted):
        cells: list[str] = []
        for cname in col_names:
            col = t_cols[cname]
            val = _apply_col_decorator(col, d.get(cname)) if cname in d else None
            cells.append(
                writer.bind_value(val, col.pg_type, context=f"{tname}.{cname} (row {r_idx})")
            )
        row_tuples.append(f"({', '.join(cells)})")
    cols_s = ", ".join(quote_ident(c) for c in col_names)
    sub = "VALUES\n" + ",\n".join(f"  {rt}" for rt in row_tuples)
    return f"(\n{indent_sql(sub)}\n) AS s({cols_s})", tuple(col_names)


def _render_merge_using_rows(
    writer: SqlWriter, mrg: Merge[object, object]
) -> tuple[str, tuple[str, ...]]:
    row_cls = mrg.source_row_type or mrg.table
    tbl = row_cls if is_concrete_table(row_cls) else mrg.table
    t_cols: Mapping[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    tname = str(getattr(tbl, "__pg_table__", tbl.__name__.lower()))
    extracted = [
        _extract_row_dict(tbl, r, by_name=False, exclude=(), overrides=())  # ty: ignore[invalid-argument-type]
        for r in mrg.source_rows
    ]
    col_names = [c for c in t_cols if any(c in d for d, _ in extracted)]
    if any(t_cols[c].pg_type.endswith("[]") for c in col_names):
        return _render_merge_using_values(writer, tname, t_cols, col_names, extracted)
    phs: list[str] = []
    u_aliases: list[str] = []
    sel_exprs: list[str] = []
    u_idx = 0
    for cname in col_names:
        col = t_cols[cname]
        arr_vals, flags, sparse_missing = _collect_merge_col_arrays(tname, cname, col, extracted)
        val_alias = f"c{u_idx}"
        u_idx += 1
        phs.append(writer.bind_value(arr_vals, f"{col.pg_type}[]", context=f"{tname}.{cname}"))
        u_aliases.append(val_alias)
        default_sql = getattr(col, "default_sql", None)
        if sparse_missing and default_sql is not None:
            flag_alias = f"c{u_idx}"
            u_idx += 1
            phs.append(writer.bind_value(flags, "bool[]"))
            u_aliases.append(flag_alias)
            sel_exprs.append(
                f"CASE WHEN u.{flag_alias} THEN u.{val_alias} ELSE {default_sql} END "
                f"AS {quote_ident(cname)}"
            )
        else:
            sel_exprs.append(f"u.{val_alias} AS {quote_ident(cname)}")
    u_cols = ", ".join([*u_aliases, "ord"])
    sub = "\n".join(
        [
            "SELECT " + ", ".join(sel_exprs),
            f"FROM unnest({', '.join(phs)}) WITH ORDINALITY AS u({u_cols})",
            "ORDER BY u.ord",
        ]
    )
    return f"(\n{indent_sql(sub)}\n) AS s", tuple(col_names)


def _render_merge_when(
    writer: SqlWriter,
    mrg: Merge[object, object],
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
) -> str:
    head_kw = {
        "matched": "WHEN MATCHED",
        "not_matched": "WHEN NOT MATCHED",
        "not_matched_by_source": "WHEN NOT MATCHED BY SOURCE",
    }[clause.match_kind]
    if clause.condition is not None:
        head_kw += f" AND {writer.render_expr(clause.condition)}"
    head_kw += " THEN"
    if clause.action == "delete":
        return f"{head_kw}\n  DELETE"
    if clause.action == "do_nothing":
        return f"{head_kw}\n  DO NOTHING"
    if clause.action == "update":
        return _render_merge_update_arm(writer, mrg, clause, source_cols, head_kw)
    return _render_merge_insert_arm(writer, mrg, clause, source_cols, head_kw)


def _render_merge_update_arm(
    writer: SqlWriter,
    mrg: Merge[object, object],
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
    head_kw: str,
) -> str:
    t_cols: Mapping[str, ColBase] = getattr(mrg.table, "__pg_columns__", {})
    on_target_cols = {tc for tc, _ in mrg.on_pairs}
    excl = set(clause.exclude)
    assign_map: dict[str, object] = {}
    if clause.by_name:
        for sc in source_cols:
            if sc in on_target_cols or sc in excl or sc not in t_cols:
                continue
            col = t_cols[sc]
            if (
                getattr(col, "generated", None) is not None
                or getattr(col, "immutable", False)
                or getattr(col, "is_created_at", False)
                or getattr(col, "is_updated_at", False)
                or getattr(col, "identity", False)
            ):
                continue
            assign_map[sc] = ("__src_col__", sc)
    assign_map.update(clause.assignments)
    stamp_col = _updated_at_stamp_col(mrg.table, set(assign_map.keys()))
    set_lines: list[str] = []
    for k, v in assign_map.items():
        rhs = _render_merge_rhs(
            writer,
            mrg,
            t_cols[k],
            v,
            for_source=(
                clause.match_kind != "not_matched_by_source" and k not in clause.target_ref_keys
            ),
        )
        set_lines.append(f"    {quote_ident(k)} = {rhs}")
    if stamp_col is not None:
        set_lines.append(f"    {quote_ident(stamp_col)} = now()")
    return f"{head_kw}\n  UPDATE SET\n" + ",\n".join(set_lines)


def _render_merge_insert_arm(
    writer: SqlWriter,
    mrg: Merge[object, object],
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
    head_kw: str,
) -> str:
    t_cols: Mapping[str, ColBase] = getattr(mrg.table, "__pg_columns__", {})
    excl = set(clause.exclude)
    assign_map: dict[str, object] = {}
    if clause.by_name:
        for sc in source_cols:
            if sc in excl or sc not in t_cols:
                continue
            col = t_cols[sc]
            if (
                getattr(col, "generated", None) is not None
                or getattr(col, "is_created_at", False)
                or getattr(col, "is_updated_at", False)
                or getattr(col, "identity", False)
            ):
                continue
            assign_map[sc] = ("__src_col__", sc)
    assign_map.update(clause.assignments)
    cols_sql = ", ".join(quote_ident(k) for k in assign_map)
    vals_sql = ", ".join(
        _render_merge_rhs(writer, mrg, t_cols[k], v, for_source=True) for k, v in assign_map.items()
    )
    return "\n".join([head_kw, f"  INSERT ({cols_sql})", f"  VALUES ({vals_sql})"])


def _render_merge_rhs(
    writer: SqlWriter,
    mrg: Merge[object, object],
    col: ColBase,
    val: object,
    *,
    for_source: bool,
) -> str:
    if isinstance(val, tuple) and len(val) == 2 and val[0] == "__src_col__":
        return f"s.{quote_ident(str(val[1]))}"
    if isinstance(val, ColBase):
        # When merging a table with itself, Col refs in WHEN MATCHED / NOT MATCHED
        # refer to source `s.<col>` unless NOT MATCHED BY SOURCE.
        if for_source and getattr(val, "owner", None) is mrg.table:
            return f"s.{quote_ident(val.name)}"
        return writer.render_expr(val)
    if isinstance(val, ExprBase):
        return writer.render_expr(val)
    transformed = _apply_col_decorator(col, val)
    return writer.bind_value(transformed, col.pg_type)
