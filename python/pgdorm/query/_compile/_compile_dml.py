"""Canonical PG 18/19 `UPDATE`, `UPDATE MANY`, `DELETE`, `TRUNCATE`, and `RETURNING` compilers."""

from collections.abc import Mapping, Sequence

from pgdorm.model import AliasedExpr, ColBase, ExprBase, QueryBuildError, Table
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Delete,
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
from pgdorm.query._clauses import MergeActionRef, NewRef, OldRef, UnsafeDmlError
from pgdorm.query._compile._compile_insert import (
    apply_col_decorator,
    bind_cell,
    compile_insert_body,
    compile_insert_many_body,
    extract_row_dict,
    updated_at_stamp_col,
    validate_unnest_elem,
)
from pgdorm.query._compile._compile_joins import (
    default_filter_predicate,
    render_unnest_source,
    sti_discriminator_predicate,
)
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._writer import SqlWriter

# Backward-compatible internal aliases used by _compile_merge and _helpers
_apply_col_decorator = apply_col_decorator
_extract_row_dict = extract_row_dict
_updated_at_stamp_col = updated_at_stamp_col
_validate_unnest_elem = validate_unnest_elem


def _check_dml_source_aliases(table: type[Table], sources: Sequence[object]) -> None:
    target_alias = str(getattr(table, "__pg_table__", table.__name__.lower()))
    seen = {target_alias}
    for src in sources:
        alias = source_alias_name(src)
        if alias in seen:
            hint = " (use Table.alias(...) to self-join)" if is_concrete_table(src) else ""
            raise QueryBuildError(f"Duplicate FROM/USING alias {alias!r}{hint}")
        seen.add(alias)


def _render_dml_sources(writer: SqlWriter, sources: Sequence[object]) -> str:
    parts: list[str] = []
    for src in sources:
        if isinstance(src, UnnestSource):
            parts.append(render_unnest_source(writer, src))
        elif isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
            parts.append(quote_ident(src.name))
        else:
            parts.append(writer.format_table_ref(src))  # ty: ignore[invalid-argument-type]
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
    t_cols: Mapping[str, ColBase] = getattr(upd.table, "__pg_columns__", {})
    prev_qual = writer.qualify_cols
    writer.qualify_cols = bool(upd.from_sources)
    try:
        set_parts = [
            f"{quote_ident(cname)} = {bind_cell(writer, upd.table, t_cols[cname], val)}"
            for cname, val in upd.assignments
        ]
        stamp_col = updated_at_stamp_col(upd.table, {c for c, _ in upd.assignments})
        if stamp_col is not None:
            set_parts.append(f"{quote_ident(stamp_col)} = now()")
        lines = [f"UPDATE {tbl_sql}"]
        lines.append(
            f"SET {set_parts[0]}"
            if len(set_parts) == 1
            else "SET\n" + ",\n".join(f"  {p}" for p in set_parts)
        )
        if upd.from_sources:
            lines.append(f"FROM {_render_dml_sources(writer, upd.from_sources)}")
        where_parts = _dml_where_parts(
            writer,
            upd.table,
            upd.where_preds,
            upd.unfiltered_reason is not None,
            extra_sources=upd.from_sources,
        )
        if where_parts:
            lines.append(f"WHERE {' AND '.join(where_parts)}")
        return "\n".join(lines)
    finally:
        writer.qualify_cols = prev_qual


def compile_update_many_body(writer: SqlWriter, upd: UpdateMany[object]) -> str:
    """Compile constant-shape `UpdateMany` (`UPDATE ... SET ... FROM unnest(...) AS _u(...)`)."""
    tbl_sql = writer.format_table_ref(upd.table)
    tname = str(getattr(upd.table, "__pg_table__", upd.table.__name__.lower()))
    t_cols: Mapping[str, ColBase] = getattr(upd.table, "__pg_columns__", {})
    set_parts = [f"{quote_ident(c)} = _u.{quote_ident(c)}" for c in upd.field_cols]
    stamp_col = updated_at_stamp_col(upd.table, set(upd.field_cols))
    if stamp_col is not None:
        set_parts.append(f"{quote_ident(stamp_col)} = now()")
    phs: list[str] = []
    u_cols: list[str] = []
    for cname, vals in upd.col_arrays:
        col = t_cols[cname]
        transformed = [apply_col_decorator(col, v) for v in vals]
        phs.append(writer.bind_value(transformed, f"{col.pg_type}[]", context=f"{tname}.{cname}"))
        u_cols.append(quote_ident(cname))
    u_cols.append("ord")
    where_parts = [
        f"{quote_ident(tname)}.{quote_ident(k)} = _u.{quote_ident(k)}" for k in upd.key_cols
    ]
    prev_qual = writer.qualify_cols
    writer.qualify_cols = True
    try:
        sti_p = sti_discriminator_predicate(upd.table)
        if sti_p is not None:
            where_parts.append(writer.render_expr(sti_p))
        df_p = default_filter_predicate(upd.table, unfiltered=upd.unfiltered_reason is not None)
        if df_p is not None:
            where_parts.append(writer.render_expr(df_p))
    finally:
        writer.qualify_cols = prev_qual
    set_line = (
        f"SET {set_parts[0]}"
        if len(set_parts) == 1
        else "SET\n" + ",\n".join(f"  {p}" for p in set_parts)
    )
    return (
        f"UPDATE {tbl_sql}\n"
        f"{set_line}\n"
        f"FROM unnest({', '.join(phs)}) WITH ORDINALITY AS _u({', '.join(u_cols)})\n"
        f"WHERE {' AND '.join(where_parts)}"
    )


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
    prev_qual = writer.qualify_cols
    writer.qualify_cols = bool(del_stmt.using_sources)
    try:
        lines = ["DELETE " + f"FROM {tbl_sql}"]
        if del_stmt.using_sources:
            lines.append(f"USING {_render_dml_sources(writer, del_stmt.using_sources)}")
        where_parts = _dml_where_parts(
            writer,
            del_stmt.table,
            del_stmt.where_preds,
            del_stmt.unfiltered_reason is not None,
            extra_sources=del_stmt.using_sources,
        )
        if where_parts:
            lines.append(f"WHERE {' AND '.join(where_parts)}")
        return "\n".join(lines)
    finally:
        writer.qualify_cols = prev_qual


def compile_truncate_body(writer: SqlWriter, trunc: Truncate[object]) -> str:
    """Compile `TRUNCATE TABLE pg_temp.<temp_table>`."""
    return f"TRUNCATE TABLE {writer.format_table_ref(trunc.table)}"


def _dml_where_parts(
    writer: SqlWriter,
    table: type[Table],
    preds: tuple[ExprBase, ...],
    unfiltered: bool,
    *,
    extra_sources: Sequence[object] = (),
) -> list[str]:
    exprs: list[ExprBase] = []
    for src in (table, *extra_sources):
        if not is_concrete_table(src):
            continue
        sti_p = sti_discriminator_predicate(src)  # ty: ignore[invalid-argument-type]
        if sti_p is not None:
            exprs.append(sti_p)
        df_p = default_filter_predicate(src, unfiltered=unfiltered)  # ty: ignore[invalid-argument-type]
        if df_p is not None:
            exprs.append(df_p)
    exprs.extend(preds)
    prec = 20 if len(exprs) > 1 else 0
    return [writer.render_expr(p, parent_prec=prec) for p in exprs]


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
    has_extra_sources = bool(
        isinstance(stmt, UpdateMany)
        or getattr(stmt, "from_sources", ())
        or getattr(stmt, "using_sources", ())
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


def _render_returning_item(
    writer: SqlWriter, item: object, *, qualify_target_as: str | None
) -> list[str]:
    if is_concrete_table(item):
        tbl = unwrap_table_cls(item)
        cols = list(getattr(tbl, "__pg_columns__", {}).keys())
        if getattr(tbl, "__pg_optimistic_lock__", False) and "xmin" not in cols:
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


__all__ = [
    "compile_delete_body",
    "compile_insert_body",
    "compile_insert_many_body",
    "compile_truncate_body",
    "compile_update_body",
    "compile_update_many_body",
    "render_returning_clause",
]
