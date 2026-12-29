"""`INSERT`, `INSERT ... SELECT`, `INSERT MANY`, and `ON CONFLICT` SQL compilers."""

from collections.abc import Mapping, Sequence

from pgdorm.enums import RowLockMode
from pgdorm.model import ColBase, ExprBase, QueryBuildError, Table, UnsetType
from pgdorm.query._ast import Insert, InsertMany, OnConflictSpec
from pgdorm.query._clauses import excluded, quote_ident
from pgdorm.query._compile._bind import coerce_unnest_column
from pgdorm.query._compile._row_extract import (
    apply_col_decorator,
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
    prev_qual = writer.qualify_cols
    writer.qualify_cols = False
    try:
        rendered = [
            quote_ident(it) if isinstance(it, str) else f"({writer.render_expr(it)})"
            for it in items
        ]
        target_sql = f" ({', '.join(rendered)})"
        if oc.target_where is not None:
            target_sql += f" WHERE {writer.render_expr(oc.target_where)}"
        return target_sql
    finally:
        writer.qualify_cols = prev_qual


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
    prev_qual = writer.qualify_cols
    prev_scope = writer.push_table_scope({table.__pg_meta__.table: table.__pg_meta__.schema})
    writer.qualify_cols = True
    try:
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
    finally:
        writer.qualify_cols = prev_qual
        writer.table_scope = prev_scope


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
        cols_s = ", ".join(quote_ident(c) for c in ins.from_select_cols)
        prev_scope = writer.table_scope
        writer.table_scope = None
        try:
            sub_sql = render_any_stmt(writer, ins.from_select_query, False)
        finally:
            writer.table_scope = prev_scope
        oc_sql = _render_on_conflict(
            writer, ins.table, ins.on_conflict, supplied_cols=ins.from_select_cols
        )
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
    prev_scope = writer.push_table_scope(
        {ins.table.__pg_meta__.table: ins.table.__pg_meta__.schema}
    )
    try:
        phs = ", ".join(bind_cell(writer, ins.table, t_cols[c], vals[c]) for c in col_names)
    finally:
        writer.table_scope = prev_scope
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
                    f"insert_many() row {idx} is missing required column {cname!r} "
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


def bind_unnest_col_array(
    writer: SqlWriter, tname: str, col: ColBase, arr_vals: Sequence[object]
) -> str:
    """Validate, coerce, and bind an UNNEST column array, casting custom/OID-0 types."""
    coerced, arr_info, custom_tag = coerce_unnest_column(
        arr_vals, col.pg_type, ctx_prefix=f"{tname}.{col.name}"
    )
    ph = writer.bind_prevalidated(coerced, arr_info, custom_tag=custom_tag)
    if arr_info.oid == 0 or col.pg_type.startswith("custom:"):
        ph = f"cast({ph} AS {arr_info.sql})"
    return ph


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
                    f"insert_many() row 0 is missing required column {cname!r} "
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
        raise QueryBuildError("insert_many() requires at least 1 row")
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
            "insert_many() does not support SQL Expr values; "
            "use pg.insert(...).values(...) or pipe.stage(...) + pg.merge(...)"
        )
    if _needs_values_fallback(t_cols, all_col_names, extracted):
        return _compile_insert_many_values(
            writer, ins.table, tbl_sql, all_col_names, extracted, ins.on_conflict, supplied_union
        )
    return _compile_insert_many_unnest(
        writer, ins.table, tbl_sql, all_col_names, extracted, ins.on_conflict, supplied_union
    )


def _compile_insert_many_unnest(
    writer: SqlWriter,
    table: type[Table],
    tbl_sql: str,
    col_names: list[str],
    extracted: list[tuple[dict[str, object], set[str]]],
    oc: OnConflictSpec | None,
    supplied_cols: list[str],
) -> str:
    t_cols = table.__pg_meta__.columns
    tname = table.__pg_meta__.table or table.__name__.lower()
    unnest_phs: list[str] = []
    unnest_aliases: list[str] = []
    select_exprs: list[str] = []
    u_idx = 0
    for cname in col_names:
        col = t_cols[cname]
        sparse_missing = any(cname not in d for d, _ in extracted)
        arr_vals, present_flags = _collect_unnest_column(col, cname, extracted)
        val_alias = f"c{u_idx}"
        u_idx += 1
        unnest_phs.append(bind_unnest_col_array(writer, tname, col, arr_vals))
        unnest_aliases.append(val_alias)
        default_sql = col.default_sql
        if sparse_missing and default_sql is not None:
            flag_alias = f"c{u_idx}"
            u_idx += 1
            unnest_phs.append(writer.bind_value(present_flags, "bool[]"))
            unnest_aliases.append(flag_alias)
            select_exprs.append(
                f"CASE WHEN u.{flag_alias} THEN u.{val_alias} ELSE {default_sql} END"
            )
        else:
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


def _collect_unnest_column(
    col: ColBase,
    cname: str,
    extracted: list[tuple[dict[str, object], set[str]]],
) -> tuple[list[object], list[bool]]:
    arr_vals: list[object] = []
    flags: list[bool] = []
    fallback = None if isinstance(col.default, UnsetType) else col.default
    for d, _ in extracted:
        if cname in d:
            arr_vals.append(apply_col_decorator(col, d[cname]))
            flags.append(True)
        else:
            arr_vals.append(fallback)
            flags.append(False)
    return arr_vals, flags


def _compile_insert_many_values(
    writer: SqlWriter,
    table: type[Table],
    tbl_sql: str,
    col_names: list[str],
    extracted: list[tuple[dict[str, object], set[str]]],
    oc: OnConflictSpec | None,
    supplied_cols: list[str],
) -> str:
    t_cols = table.__pg_meta__.columns
    row_sqls: list[str] = []
    for row_idx, (d, _) in enumerate(extracted):
        cells: list[str] = []
        for cname in col_names:
            if cname in d:
                cells.append(bind_cell(writer, table, t_cols[cname], d[cname], row_idx=row_idx))
            else:
                cells.append("DEFAULT")
        row_sqls.append(f"({', '.join(cells)})")
    cols_s = ", ".join(quote_ident(c) for c in col_names)
    oc_sql = _render_on_conflict(writer, table, oc, supplied_cols=supplied_cols)
    return f"INSERT INTO {tbl_sql} ({cols_s})\nVALUES {', '.join(row_sqls)}{oc_sql}"
