"""Canonical PG 18/19 `UPDATE`, `UPDATE MANY`, `DELETE`, `TRUNCATE`, and `RETURNING` compilers."""

from collections.abc import Sequence

from pgdorm.model import AliasedExpr, ExprBase, QueryBuildError, Table
from pgdorm.query._ast import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Delete,
    Executable,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    RecursiveCte,
    Returning,
    Truncate,
    UnnestSource,
    Update,
    UpdateMany,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import MergeActionRef, NewRef, OldRef, UnsafeDmlError, quote_ident
from pgdorm.query._compile._compile_insert import (
    apply_col_decorator,
    bind_cell,
    bind_unnest_col_array,
    updated_at_stamp_col,
)
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    render_unnest_source,
    source_scope_entries,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._sql_fmt import (
    Sql,
    format_set_clause,
    format_unnest_with_ordinality,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter


def _check_dml_source_aliases(table: type[Table], sources: Sequence[object]) -> None:
    target_alias = table.__pg_meta__.table or table.__name__.lower()
    seen = {target_alias}
    for src in sources:
        alias = source_alias_name(src)
        if alias in seen:
            hint = " (use Table.alias(...) to self-join)" if is_concrete_table(src) else ""
            raise QueryBuildError(f"Duplicate FROM/USING alias {alias!r}{hint}")
        seen.add(alias)


def _render_dml_sources(
    writer: SqlWriter, sources: Sequence[AnyTableLike | AnyCte | UnnestSource]
) -> str:
    parts: list[str] = []
    for src in sources:
        if isinstance(src, UnnestSource):
            parts.append(render_unnest_source(writer, src))
        elif isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
            parts.append(quote_ident(src.name))
        else:
            parts.append(writer.format_table_ref(src))
    return ", ".join(parts)


def compile_update_body(writer: SqlWriter, upd: Update[object]) -> str:
    """Compile `Update` with full-table safety guard, STI scoping, and `updated_at = now()`."""
    if not upd.assignments:
        raise QueryBuildError("Update statement requires at least one .set(...) assignment")
    if not upd.where_preds and upd.allow_full_table_reason is None:
        raise UnsafeDmlError(
            f"UPDATE on {upd.table.__name__} requires .where(...) or .allow_full_table(reason=...)"
        )
    if upd.from_sources:
        _check_dml_source_aliases(upd.table, upd.from_sources)
    tbl_sql = writer.format_table_ref(upd.table)
    t_cols = upd.table.__pg_meta__.columns
    prev_qual, prev_allow, prev_unf = writer.qualify_cols, writer.allow_seq_scan, writer.unfiltered
    prev_scope = writer.push_table_scope(source_scope_entries((upd.table, *upd.from_sources)))
    writer.qualify_cols = bool(upd.from_sources)
    writer.allow_seq_scan = upd.allow_seq_scan_reason is not None
    writer.unfiltered = upd.unfiltered_reason is not None
    try:
        set_parts = [
            f"{quote_ident(cname)} = {bind_cell(writer, upd.table, t_cols[cname], val)}"
            for cname, val in upd.assignments
        ]
        stamp_col = updated_at_stamp_col(upd.table, {c for c, _ in upd.assignments})
        if stamp_col is not None:
            set_parts.append(f"{quote_ident(stamp_col)} = now()")
        lines = [f"UPDATE {tbl_sql}", format_set_clause(set_parts)]
        if upd.from_sources:
            lines.append(f"FROM {_render_dml_sources(writer, upd.from_sources)}")
        where_sql = _dml_where_sql(
            writer,
            upd.table,
            upd.where_preds,
            upd.unfiltered_reason is not None,
            extra_sources=upd.from_sources,
        )
        if where_sql:
            lines.append(f"WHERE {where_sql}")
        return "\n".join(lines)
    finally:
        writer.qualify_cols, writer.allow_seq_scan, writer.unfiltered = (
            prev_qual,
            prev_allow,
            prev_unf,
        )
        writer.table_scope = prev_scope


def compile_update_many_body(writer: SqlWriter, upd: UpdateMany[object]) -> str:
    """Compile constant-shape `UpdateMany` (`UPDATE ... SET ... FROM unnest(...) AS _u(...)`)."""
    tbl_sql = writer.format_table_ref(upd.table)
    upd_meta = upd.table.__pg_meta__
    tname = upd_meta.table or upd.table.__name__.lower()
    t_cols = upd_meta.columns
    set_parts = [f"{quote_ident(c)} = _u.{quote_ident(c)}" for c in upd.field_cols]
    stamp_col = updated_at_stamp_col(upd.table, set(upd.field_cols))
    if stamp_col is not None:
        set_parts.append(f"{quote_ident(stamp_col)} = now()")
    phs: list[str] = []
    u_col_names: list[str] = []
    for cname, vals in upd.col_arrays:
        col = t_cols[cname]
        transformed = [apply_col_decorator(col, v) for v in vals]
        phs.append(bind_unnest_col_array(writer, tname, col, transformed))
        u_col_names.append(cname)
    where_parts: list[str | ExprBase] = [
        f"{quote_ident(tname)}.{quote_ident(k)} = _u.{quote_ident(k)}" for k in upd.key_cols
    ]
    prev_qual = writer.qualify_cols
    prev_scope = writer.push_table_scope({**source_scope_entries((upd.table,)), "_u": None})
    writer.qualify_cols = True
    try:
        sti_p = sti_discriminator_predicate(upd.table)
        if sti_p is not None:
            where_parts.append(sti_p)
        df_p = default_filter_predicate(upd.table, unfiltered=upd.unfiltered_reason is not None)
        if df_p is not None:
            where_parts.append(df_p)
        where_sql = writer.render_conjunction(where_parts)
    finally:
        writer.qualify_cols = prev_qual
        writer.table_scope = prev_scope
    set_line = format_set_clause(set_parts)
    unnest_sql = format_unnest_with_ordinality(phs, u_col_names, alias="_u")
    return f"UPDATE {tbl_sql}\n{set_line}\nFROM {unnest_sql}\nWHERE {where_sql}"


def compile_delete_body(writer: SqlWriter, del_stmt: Delete[object]) -> str:
    """Compile `Delete` with full-table safety guard, STI scoping, and `USING`."""
    if not del_stmt.where_preds and del_stmt.allow_full_table_reason is None:
        raise UnsafeDmlError(
            f"DELETE on {del_stmt.table.__name__} requires .where(...) "
            "or .allow_full_table(reason=...)"
        )
    if del_stmt.using_sources:
        _check_dml_source_aliases(del_stmt.table, del_stmt.using_sources)
    tbl_sql = writer.format_table_ref(del_stmt.table)
    prev_qual, prev_allow, prev_unf = writer.qualify_cols, writer.allow_seq_scan, writer.unfiltered
    prev_scope = writer.push_table_scope(
        source_scope_entries((del_stmt.table, *del_stmt.using_sources))
    )
    writer.qualify_cols = bool(del_stmt.using_sources)
    writer.allow_seq_scan = del_stmt.allow_seq_scan_reason is not None
    writer.unfiltered = del_stmt.unfiltered_reason is not None
    try:
        lines = [render_sql_template(t"DELETE FROM {Sql(tbl_sql)}")]
        if del_stmt.using_sources:
            lines.append(f"USING {_render_dml_sources(writer, del_stmt.using_sources)}")
        where_sql = _dml_where_sql(
            writer,
            del_stmt.table,
            del_stmt.where_preds,
            del_stmt.unfiltered_reason is not None,
            extra_sources=del_stmt.using_sources,
        )
        if where_sql:
            lines.append(f"WHERE {where_sql}")
        return "\n".join(lines)
    finally:
        writer.qualify_cols, writer.allow_seq_scan, writer.unfiltered = (
            prev_qual,
            prev_allow,
            prev_unf,
        )
        writer.table_scope = prev_scope


def compile_truncate_body(writer: SqlWriter, trunc: Truncate[object]) -> str:
    """Compile `TRUNCATE TABLE pg_temp.<temp_table>`."""
    return f"TRUNCATE TABLE {writer.format_table_ref(trunc.table)}"


def _dml_where_sql(
    writer: SqlWriter,
    table: type[Table],
    preds: tuple[ExprBase, ...],
    unfiltered: bool,
    *,
    extra_sources: Sequence[object] = (),
) -> str:
    exprs: list[ExprBase] = []
    for src in (table, *extra_sources):
        if not is_concrete_table(src):
            continue
        sti_p = sti_discriminator_predicate(src)
        if sti_p is not None:
            exprs.append(sti_p)
        df_p = default_filter_predicate(src, unfiltered=unfiltered)
        if df_p is not None:
            exprs.append(df_p)
    exprs.extend(preds)
    return writer.render_conjunction(exprs)


def _returning_scope(stmt: Executable[object]) -> dict[str, str | None]:
    if isinstance(stmt, Update):
        return source_scope_entries((stmt.table, *stmt.from_sources))
    if isinstance(stmt, UpdateMany):
        return {**source_scope_entries((stmt.table,)), "_u": None}
    if isinstance(stmt, Delete):
        return source_scope_entries((stmt.table, *stmt.using_sources))
    if isinstance(stmt, Merge):
        src = stmt.source
        s_schema = unwrap_table_cls(src).__pg_meta__.schema if is_concrete_table(src) else None
        return {"t": stmt.table.__pg_meta__.schema, "s": s_schema}
    assert isinstance(stmt, (Insert, InsertFromSelect, InsertMany))
    return source_scope_entries((stmt.table,))


def render_returning_clause(
    writer: SqlWriter,
    ret: Returning[object],
    *,
    qualify_target_as: str | None = None,
    source_alias_map: dict[str, str] | None = None,
) -> str:
    """Render `RETURNING ...` for INSERT/UPDATE/DELETE/MERGE."""
    prev_qual = writer.qualify_cols
    prev_remap = dict(writer.alias_remap)
    stmt = ret.stmt
    prev_scope = writer.push_table_scope(_returning_scope(stmt))
    has_extra_sources = bool(
        isinstance(stmt, UpdateMany)
        or (isinstance(stmt, Update) and stmt.from_sources)
        or (isinstance(stmt, Delete) and stmt.using_sources)
    )
    if qualify_target_as or has_extra_sources:
        writer.qualify_cols = True
    if source_alias_map:
        writer.alias_remap.update(source_alias_map)
    try:
        items_sql: list[str] = []
        for item in ret.returning_items:
            items_sql.extend(
                _render_returning_item(writer, item, qualify_target_as=qualify_target_as)
            )
        if qualify_target_as and len(items_sql) >= 4:
            return "RETURNING\n" + ",\n".join(f"  {p}" for p in items_sql)
        return f"RETURNING {', '.join(items_sql)}"
    finally:
        writer.qualify_cols = prev_qual
        writer.alias_remap = prev_remap
        writer.table_scope = prev_scope


def _render_returning_item(
    writer: SqlWriter, item: object, *, qualify_target_as: str | None
) -> list[str]:
    if is_concrete_table(item):
        meta = unwrap_table_cls(item).__pg_meta__
        cols = list(meta.columns.keys())
        if meta.optimistic_lock and "xmin" not in cols:
            cols.append("xmin")
        prefix = f"{quote_ident(qualify_target_as)}." if qualify_target_as else ""
        return [f"{prefix}{quote_ident(c)}" for c in cols]
    if isinstance(item, (OldRef, NewRef)):
        base = writer.render_expr(item.to_node())
        return [f"{base} AS {quote_ident(item.output_alias)}" if item.output_alias else base]
    if isinstance(item, MergeActionRef):
        base = "merge_action()"
        return [f"{base} AS {quote_ident(item.output_alias)}" if item.output_alias else base]
    if isinstance(item, AliasedExpr):
        return [f"{writer.render_expr(item.node)} AS {quote_ident(item.name)}"]
    return [writer.render_expr(item)]
