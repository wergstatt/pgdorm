"""`INSERT`, `INSERT ... SELECT`, `INSERT MANY`, and `ON CONFLICT` SQL compilers."""

from collections.abc import Mapping, Sequence

from pgdorm.enums import RowLockMode
from pgdorm.model import ColBase, ExprBase, QueryBuildError, Table, UnsetType
from pgdorm.query._ast import Insert, InsertMany, OnConflictSpec
from pgdorm.query._clauses import excluded, quote_ident
from pgdorm.query._compile._compile_unnest import (
    bind_unnest_col_array,
    render_sparse_unnest_select,
    render_sparse_values_tuples,
)
from pgdorm.query._compile._row_extract import (
    apply_col_decorator_list,
    bind_cell,
    extract_homogeneous_columns,
    extract_row_dict,
    get_table_extract_meta,
    updated_at_stamp_col,
)
from pgdorm.query._compile._sql_fmt import format_set_clause, format_unnest_with_ordinality
from pgdorm.query._compile._writer import SqlWriter, StmtRenderer

_OC_LOCK_SQL: dict[RowLockMode, str] = {
    RowLockMode.UPDATE: "FOR UPDATE",
    RowLockMode.NO_KEY_UPDATE: "FOR NO KEY UPDATE",
    RowLockMode.SHARE: "FOR SHARE",
    RowLockMode.KEY_SHARE: "FOR KEY SHARE",
}


def _check_on_conflict_do_select(oc: OnConflictSpec | None, *, has_returning: bool) -> None:
    if oc is not None and oc.kind == "select" and not has_returning:
        raise QueryBuildError("on_conflict_do_select() requires a .returning(...) clause")


def _is_auto_upsertable_col(col: ColBase) -> bool:
    return not (
        col.generated is not None
        or col.immutable
        or col.is_created_at
        or col.is_updated_at
        or col.identity
    )


def _build_oc_assign_map(
    t_cols: Mapping[str, ColBase], oc: OnConflictSpec, supplied_cols: Sequence[str]
) -> dict[str, object]:
    target_set = set(oc.target_cols)
    excl_set = set(oc.update_exclude)
    assign_map: dict[str, object] = {}
    if oc.update_by_name:
        for cname in supplied_cols:
            if cname not in target_set and cname not in excl_set and cname in t_cols:
                col = t_cols[cname]
                if _is_auto_upsertable_col(col):
                    assign_map[cname] = excluded(col)
    assign_map.update(oc.update_assignments)
    return assign_map


def _render_conflict_arbiter(writer: SqlWriter, oc: OnConflictSpec) -> str:
    items = oc.target_items or oc.target_cols
    if not items:
        return ""
    with writer.scope(qualify_cols=False):
        rendered = [
            quote_ident(it) if isinstance(it, str) else f"({writer.render_expr(it)})"
            for it in items
        ]
        target_sql = f" ({', '.join(rendered)})"
        if oc.target_where is not None:
            target_sql += f" WHERE {writer.render_expr(oc.target_where)}"
        return target_sql


def _render_on_conflict(
    writer: SqlWriter,
    table: type[Table],
    oc: OnConflictSpec | None,
    *,
    supplied_cols: Sequence[str],
) -> str:
    if oc is None:
        return ""
    target_sql = _render_conflict_arbiter(writer, oc)
    if oc.kind == "nothing":
        return f"\nON CONFLICT{target_sql} DO NOTHING"
    if oc.kind == "select":
        writer.requires_pg19 = True
        lock_s = f" {_OC_LOCK_SQL[oc.for_lock]}" if oc.for_lock is not None else ""
        return f"\nON CONFLICT{target_sql} DO SELECT{lock_s}"
    t_cols = table.__pg_meta__.columns
    assign_map = _build_oc_assign_map(t_cols, oc, supplied_cols)
    stamp_col = updated_at_stamp_col(table, set(assign_map.keys()))
    if not assign_map and stamp_col is None:
        raise QueryBuildError("on_conflict_do_update(by_name=True) matched 0 columns")
    with writer.scope(
        qualify_cols=True,
        table_scope={table.__pg_meta__.table: table.__pg_meta__.schema},
    ):
        set_parts = [
            f"{quote_ident(cname)} = {bind_cell(writer, table, t_cols[cname], val)}"
            for cname, val in assign_map.items()
        ]
        if stamp_col is not None:
            set_parts.append(f"{quote_ident(stamp_col)} = now()")
        sql = f"\nON CONFLICT{target_sql} DO UPDATE {format_set_clause(set_parts)}"
        if oc.update_where is not None:
            sql += f"\nWHERE {writer.render_expr(oc.update_where)}"
        return sql


def compile_insert_body(
    writer: SqlWriter,
    ins: Insert[object],
    render_any_stmt: StmtRenderer,
    *,
    has_returning: bool = False,
) -> str:
    """Compile `Insert` (`DEFAULT VALUES`, `VALUES`, or `INSERT ... SELECT`)."""
    _check_on_conflict_do_select(ins.on_conflict, has_returning=has_returning)
    tbl_sql = writer.format_table_ref(ins.table)
    t_cols = ins.table.__pg_meta__.columns
    if ins.from_select_query is not None:
        meta = get_table_extract_meta(ins.table)
        inject_disc = (
            meta.disc_col is not None
            and meta.disc_val is not None
            and meta.disc_col not in ins.from_select_cols
        )
        target_cols = (
            (*ins.from_select_cols, meta.disc_col)
            if inject_disc and meta.disc_col is not None
            else ins.from_select_cols
        )
        cols_s = ", ".join(quote_ident(c) for c in target_cols)
        with writer.scope(table_scope=None):
            sub_sql = render_any_stmt(writer, ins.from_select_query, False)
        if inject_disc and meta.disc_col is not None:
            disc_ph = bind_cell(writer, ins.table, t_cols[meta.disc_col], meta.disc_val)
            src_aliases = tuple(f"_c{i}" for i in range(len(ins.from_select_cols)))
            sel_items = ", ".join([*(f"_pgd_src.{a}" for a in src_aliases), disc_ph])
            alias_cols = ", ".join(src_aliases)
            sub_sql = f"SELECT {sel_items}\nFROM (\n{sub_sql}\n) AS _pgd_src({alias_cols})"
        oc_sql = _render_on_conflict(writer, ins.table, ins.on_conflict, supplied_cols=target_cols)
        return f"INSERT INTO {tbl_sql} ({cols_s})\n{sub_sql}{oc_sql}"
    if not ins.has_values:
        return _compile_insert_no_values(writer, ins.table, tbl_sql, ins.on_conflict)
    vals, supplied = extract_row_dict(
        ins.table,
        ins.row_value,
        by_name=ins.by_name,
        exclude=ins.exclude_cols,
        overrides=ins.overrides,
    )
    if not vals:
        oc_sql = _render_on_conflict(writer, ins.table, ins.on_conflict, supplied_cols=())
        return f"INSERT INTO {tbl_sql}\nDEFAULT VALUES{oc_sql}"
    col_names = list(vals.keys())
    cols_s = ", ".join(quote_ident(c) for c in col_names)
    with writer.scope(table_scope={ins.table.__pg_meta__.table: ins.table.__pg_meta__.schema}):
        phs = ", ".join(bind_cell(writer, ins.table, t_cols[c], vals[c]) for c in col_names)
    oc_sql = _render_on_conflict(
        writer, ins.table, ins.on_conflict, supplied_cols=[c for c in col_names if c in supplied]
    )
    return f"INSERT INTO {tbl_sql} ({cols_s})\nVALUES ({phs}){oc_sql}"


def _compile_insert_no_values(
    writer: SqlWriter, table: type[Table], tbl_sql: str, oc: OnConflictSpec | None
) -> str:
    t_cols = table.__pg_meta__.columns
    required_missing: list[str] = []
    optional_cols: list[tuple[str, object]] = []
    for cname, col in t_cols.items():
        if (
            col.identity
            or col.generated is not None
            or col.default_sql is not None
            or col.is_created_at
            or col.is_updated_at
        ):
            continue
        if not isinstance(col.default, UnsetType):
            optional_cols.append((cname, col.default))
        elif col.nullable:
            optional_cols.append((cname, None))
        else:
            required_missing.append(cname)
    if required_missing:
        raise QueryBuildError(
            f"Insert statement has no .values(...) for required columns {required_missing} "
            f"on {table.__name__}"
        )
    oc_sql = _render_on_conflict(writer, table, oc, supplied_cols=())
    if not optional_cols:
        return f"INSERT INTO {tbl_sql}\nDEFAULT VALUES{oc_sql}"
    cols_s = ", ".join(quote_ident(c) for c, _ in optional_cols)
    phs = ", ".join(bind_cell(writer, table, t_cols[c], v) for c, v in optional_cols)
    return f"INSERT INTO {tbl_sql} ({cols_s})\nVALUES ({phs}){oc_sql}"


def _check_sparse_required_cols(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    extracted: list[tuple[dict[str, object], set[str]]],
) -> None:
    req_cols = [
        c
        for c, col in t_cols.items()
        if not col.nullable
        and not col.identity
        and col.generated is None
        and not col.server_managed
        and not col.is_created_at
        and not col.is_updated_at
        and not col.is_public_id
        and col.default_sql is None
        and col.default_factory is None
        and isinstance(col.default, UnsetType)
    ]
    for idx, (row_dict, _) in enumerate(extracted):
        for cname in req_cols:
            if cname not in row_dict:
                raise QueryBuildError(
                    f"insert().values() row {idx} is missing required column {cname!r} "
                    f"on {table.__name__}"
                )


def _needs_values_fallback(
    t_cols: Mapping[str, ColBase],
    col_names: Sequence[str],
    extracted: list[tuple[dict[str, object], set[str]]],
) -> bool:
    for cname in col_names:
        col = t_cols[cname]
        if col.pg_type.endswith("[]"):
            return True
        if (
            any(cname not in d for d, _ in extracted)
            and col.default_sql is None
            and (
                col.identity
                or col.server_managed
                or col.is_public_id
                or col.is_created_at
                or col.is_updated_at
            )
        ):
            return True
    return False


def _compile_insert_many_unnest_columnar(
    writer: SqlWriter,
    table: type[Table],
    tbl_sql: str,
    col_names: list[str],
    col_arrays: list[list[object]],
    oc: OnConflictSpec | None,
    supplied_cols: list[str],
) -> str:
    meta = get_table_extract_meta(table)
    tname = table.__pg_meta__.table or table.__name__.lower()
    unnest_phs: list[str] = []
    unnest_aliases: list[str] = []
    select_exprs: list[str] = []
    for u_idx, (cname, raw_arr) in enumerate(zip(col_names, col_arrays, strict=True)):
        cm = meta.col_map[cname]
        arr_vals = apply_col_decorator_list(cm, raw_arr)
        val_alias = f"c{u_idx}"
        unnest_phs.append(bind_unnest_col_array(writer, tname, cm.col, arr_vals))
        unnest_aliases.append(val_alias)
        select_exprs.append(f"u.{val_alias}")
    cols_s = ", ".join(quote_ident(c) for c in col_names)
    unnest_sql = format_unnest_with_ordinality(unnest_phs, unnest_aliases, alias="u")
    oc_sql = _render_on_conflict(writer, table, oc, supplied_cols=supplied_cols)
    return (
        f"INSERT INTO {tbl_sql} ({cols_s})\n"
        f"SELECT {', '.join(select_exprs)}\n"
        f"FROM {unnest_sql}\n"
        f"ORDER BY u.ord{oc_sql}"
    )


def _pick_default_insert_col(table: type[Table]) -> str:
    t_cols = table.__pg_meta__.columns
    for cname, col in t_cols.items():
        if col.generated is None and not col.identity:
            return cname
    return next(cname for cname, col in t_cols.items() if col.generated is None)


def _compile_insert_many_default_only(
    writer: SqlWriter,
    table: type[Table],
    tbl_sql: str,
    row_count: int,
    oc: OnConflictSpec | None,
) -> str:
    col_name = _pick_default_insert_col(table)
    rows_sql = ", ".join("(DEFAULT)" for _ in range(row_count))
    oc_sql = _render_on_conflict(writer, table, oc, supplied_cols=())
    return f"INSERT INTO {tbl_sql} ({quote_ident(col_name)})\nVALUES {rows_sql}{oc_sql}"


def _try_compile_insert_many_homogeneous(
    writer: SqlWriter, ins: InsertMany[object], tbl_sql: str
) -> str | None:
    meta = get_table_extract_meta(ins.table)
    hom = extract_homogeneous_columns(
        ins.table,
        ins.rows,
        by_name=ins.by_name,
        exclude=ins.exclude_cols,
        overrides=ins.overrides,
        reject_expr=True,
    )
    if hom is None:
        return None
    col_names, col_arrays, supplied_union = hom
    if ins.by_name:
        present_set = set(col_names)
        for cname in meta.required_sparse_cols:
            if cname not in present_set:
                raise QueryBuildError(
                    f"insert().values() row 0 is missing required column {cname!r} "
                    f"on {ins.table.__name__}"
                )
    if not col_names:
        return _compile_insert_many_default_only(
            writer, ins.table, tbl_sql, len(ins.rows), ins.on_conflict
        )
    if any(meta.col_map[c].pg_type.endswith("[]") for c in col_names):
        return None
    return _compile_insert_many_unnest_columnar(
        writer, ins.table, tbl_sql, col_names, col_arrays, ins.on_conflict, supplied_union
    )


def compile_insert_many_body(
    writer: SqlWriter, ins: InsertMany[object], *, has_returning: bool = False
) -> str:
    """Compile `InsertMany` into constant-shape `UNNEST ... WITH ORDINALITY` or `VALUES`."""
    _check_on_conflict_do_select(ins.on_conflict, has_returning=has_returning)
    if not ins.rows:
        raise QueryBuildError("insert().values() requires at least 1 row")
    tbl_sql = writer.format_table_ref(ins.table)
    fast_sql = _try_compile_insert_many_homogeneous(writer, ins, tbl_sql)
    if fast_sql is not None:
        return fast_sql
    t_cols = ins.table.__pg_meta__.columns
    extracted = [
        extract_row_dict(
            ins.table, row, by_name=ins.by_name, exclude=ins.exclude_cols, overrides=ins.overrides
        )
        for row in ins.rows
    ]
    if ins.by_name:
        _check_sparse_required_cols(ins.table, t_cols, extracted)
    all_col_names = [c for c in t_cols if any(c in d for d, _ in extracted)]
    if not all_col_names:
        return _compile_insert_many_default_only(
            writer, ins.table, tbl_sql, len(ins.rows), ins.on_conflict
        )
    supplied_union = [c for c in all_col_names if all(c in s for _, s in extracted)]
    has_expr_val = any(isinstance(v, ExprBase) for d, _ in extracted for v in d.values())
    if has_expr_val:
        raise QueryBuildError(
            "insert().values() does not support SQL Expr values; "
            "use single-row pgd.insert(...).values(...) or pipe.stage(...) + pgd.merge(...)"
        )
    cols_s = ", ".join(quote_ident(c) for c in all_col_names)
    oc_sql = _render_on_conflict(writer, ins.table, ins.on_conflict, supplied_cols=supplied_union)
    if _needs_values_fallback(t_cols, all_col_names, extracted):
        row_tuples = render_sparse_values_tuples(
            writer,
            ins.table,
            all_col_names,
            [d for d, _ in extracted],
            missing_as_default=True,
        )
        return f"INSERT INTO {tbl_sql} ({cols_s})\nVALUES {', '.join(row_tuples)}{oc_sql}"
    sel_sql = render_sparse_unnest_select(
        writer, ins.table, all_col_names, extracted, alias_output=False
    )
    return f"INSERT INTO {tbl_sql} ({cols_s})\n{sel_sql}{oc_sql}"
