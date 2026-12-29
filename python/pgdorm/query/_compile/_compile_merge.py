"""Canonical PostgreSQL 17/18/19 `MERGE INTO` SQL compiler."""

from collections.abc import Mapping, Sequence

from pgdorm.model import ColBase, ExprBase, QueryBuildError, Table, TableInfo, UnsetType
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Merge,
    MergeWhenClause,
    ReadQuery,
    RecursiveCte,
    Select,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import UnsafeDmlError, quote_ident
from pgdorm.query._compile._compile_insert import bind_unnest_col_array
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._row_extract import (
    apply_col_decorator,
    extract_row_dict,
    updated_at_stamp_col,
)
from pgdorm.query._compile._sql_fmt import (
    Sql,
    SqlJoin,
    format_set_clause,
    format_unnest_with_ordinality,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, StmtRenderer, indent_sql


def merge_alias_map(mrg: Merge[object, object]) -> dict[str, str]:
    """Return `{relation_name: 't'|'s'}` alias remap for `MERGE` expressions & `RETURNING`."""
    tname = mrg.table.__pg_meta__.table or mrg.table.__name__.lower()
    remap: dict[str, str] = {tname: "t"}
    src = mrg.source
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        remap[src.name] = "s"
    elif is_concrete_table(src):
        sname = source_alias_name(src)
        if sname != tname:
            remap[sname] = "s"
    elif isinstance(src, Select):
        inner_src = src.source
        if inner_src is not None and is_concrete_table(inner_src):
            sname = source_alias_name(inner_src)
            if sname != tname:
                remap[sname] = "s"
    return remap


def compile_merge_body(
    writer: SqlWriter,
    mrg: Merge[object, object],
    render_any_stmt: StmtRenderer,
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
    prev_scope = writer.table_scope
    writer.table_scope = None
    try:
        using_sql, source_cols = _render_merge_using(writer, mrg, render_any_stmt)
    finally:
        writer.table_scope = prev_scope
    remap = merge_alias_map(mrg)
    src = mrg.source
    s_schema = unwrap_table_cls(src).__pg_meta__.schema if is_concrete_table(src) else None
    prev_qual = writer.qualify_cols
    prev_remap = dict(writer.alias_remap)
    prev_scope = writer.push_table_scope({"t": mrg.table.__pg_meta__.schema, "s": s_schema})
    writer.qualify_cols = True
    writer.alias_remap.update(remap)
    try:
        if mrg.on_never_flag:
            on_sql = "ON FALSE"
        else:
            on_parts: list[str | ExprBase] = (
                [mrg.on_pred]
                if mrg.on_pred is not None
                else [f"t.{quote_ident(tc)} = s.{quote_ident(sc)}" for tc, sc in mrg.on_pairs]
            )
            if (sti_t := sti_discriminator_predicate(mrg.table)) is not None:
                on_parts.append(sti_t)
            if (df_t := default_filter_predicate(mrg.table, unfiltered=False)) is not None:
                on_parts.append(df_t)
            on_sql = f"ON {writer.render_conjunction(on_parts)}"
        lines = [f"MERGE INTO {tbl_sql} AS t", f"USING {using_sql}", on_sql]
        for clause in mrg.when_clauses:
            lines.append(_render_merge_when(writer, mrg, clause, source_cols))
        return "\n".join(lines)
    finally:
        writer.qualify_cols = prev_qual
        writer.alias_remap = prev_remap
        writer.table_scope = prev_scope


def _check_merge_by_source_safety(mrg: Merge[object, object]) -> None:
    if mrg.allow_full_table_reason is not None:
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
    render_any_stmt: StmtRenderer,
) -> tuple[str, tuple[str, ...]]:
    if mrg.source_rows:
        return render_merge_using_rows(writer, mrg)
    src = mrg.source
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return f"{quote_ident(src.name)} AS s", tuple(src._projected_cols.keys())
    if is_concrete_table(src):
        tbl = unwrap_table_cls(src)
        cols = tuple(tbl.__pg_meta__.columns.keys())
        sti_p = sti_discriminator_predicate(src)
        df_p = default_filter_predicate(src, unfiltered=False)
        preds = [p for p in (sti_p, df_p) if p is not None]
        if preds:
            col_sql = ", ".join(quote_ident(c) for c in cols)
            tbl_ref = writer.format_table_ref(src)
            where_sql = writer.render_conjunction(preds)
            return f"(\nSELECT {col_sql}\nFROM {tbl_ref}\nWHERE {where_sql}\n) AS s", cols
        return f"{writer.format_table_ref(src)} AS s", cols
    assert isinstance(src, ReadQuery)
    sub_sql = render_any_stmt(writer, src, False)
    from pgdorm.query._ast import infer_projected_cols  # noqa: PLC0415

    cols = tuple(infer_projected_cols(src).keys())
    return f"(\n{indent_sql(sub_sql)}\n) AS s", cols


def _collect_merge_col_arrays(
    cname: str,
    col: ColBase,
    extracted: Sequence[tuple[dict[str, object], set[str]]],
) -> tuple[list[object], list[bool], bool]:
    sparse_missing = any(cname not in d for d, _ in extracted)
    fallback = None if isinstance(col.default, UnsetType) else col.default
    arr_vals: list[object] = []
    flags: list[bool] = []
    for d, _ in extracted:
        if cname in d:
            arr_vals.append(apply_col_decorator(col, d[cname]))
            flags.append(True)
        else:
            arr_vals.append(fallback)
            flags.append(False)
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
            val = apply_col_decorator(col, d.get(cname)) if cname in d else None
            cells.append(
                writer.bind_value(val, col.pg_type, context=f"{tname}.{cname} (row {r_idx})")
            )
        row_tuples.append(f"({', '.join(cells)})")
    cols_s = ", ".join(quote_ident(c) for c in col_names)
    sub = "VALUES\n" + ",\n".join(f"  {rt}" for rt in row_tuples)
    return f"(\n{indent_sql(sub)}\n) AS s({cols_s})", tuple(col_names)


def render_merge_using_rows(
    writer: SqlWriter, mrg: Merge[object, object]
) -> tuple[str, tuple[str, ...]]:
    row_cls = mrg.source_row_type or mrg.table
    tbl = row_cls if isinstance(row_cls, type) and issubclass(row_cls, Table) else mrg.table
    tbl_meta = TableInfo.of(tbl)
    t_cols = tbl_meta.columns
    tname = tbl_meta.table or tbl.__name__.lower()
    extracted = [
        extract_row_dict(tbl, r, by_name=False, exclude=(), overrides=()) for r in mrg.source_rows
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
        arr_vals, flags, sparse_missing = _collect_merge_col_arrays(cname, col, extracted)
        val_alias = f"c{u_idx}"
        u_idx += 1
        phs.append(bind_unnest_col_array(writer, tname, col, arr_vals))
        u_aliases.append(val_alias)
        default_sql = col.default_sql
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
    unnest_sql = format_unnest_with_ordinality(phs, u_aliases, alias="u")
    sub = render_sql_template(
        t"SELECT {SqlJoin(sel_exprs)}\nFROM {Sql(unnest_sql)}\nORDER BY u.ord"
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
    t_cols = mrg.table.__pg_meta__.columns
    on_target_cols = {tc for tc, _ in mrg.on_pairs}
    excl = set(clause.exclude)
    assign_map: dict[str, object] = {}
    if clause.by_name:
        for sc in source_cols:
            if sc in on_target_cols or sc in excl or sc not in t_cols:
                continue
            col = t_cols[sc]
            if (
                col.generated is not None
                or col.immutable
                or col.is_created_at
                or col.is_updated_at
                or col.identity
            ):
                continue
            assign_map[sc] = ("__src_col__", sc)
    assign_map.update(clause.assignments)
    stamp_col = updated_at_stamp_col(mrg.table, set(assign_map.keys()))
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
        set_lines.append(f"{quote_ident(k)} = {rhs}")
    if stamp_col is not None:
        set_lines.append(f"{quote_ident(stamp_col)} = now()")
    set_sql = format_set_clause(
        set_lines, prefix="  UPDATE SET", indent="    ", single_inline=False
    )
    return f"{head_kw}\n{set_sql}"


def _render_merge_insert_arm(
    writer: SqlWriter,
    mrg: Merge[object, object],
    clause: MergeWhenClause,
    source_cols: tuple[str, ...],
    head_kw: str,
) -> str:
    t_cols = mrg.table.__pg_meta__.columns
    excl = set(clause.exclude)
    assign_map: dict[str, object] = {}
    if clause.by_name:
        for sc in source_cols:
            if sc in excl or sc not in t_cols:
                continue
            col = t_cols[sc]
            if col.generated is not None or col.is_created_at or col.is_updated_at or col.identity:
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
        if for_source and val.owner is mrg.table:
            return f"s.{quote_ident(val.name)}"
        return writer.render_expr(val)
    if isinstance(val, ExprBase):
        return writer.render_expr(val)
    transformed = apply_col_decorator(col, val)
    return writer.bind_value(transformed, col.pg_type)
