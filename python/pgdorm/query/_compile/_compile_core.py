"""Core AST-to-`CompiledQuery` compiler and hydration-target resolver (below `_prepare.py`)."""

from collections.abc import Callable

from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    PgType,
    QueryBuildError,
    Table,
    TableInfo,
    TypeTable,
)
from pgdorm.query._ast import (
    Cte,
    Delete,
    Executable,
    FuncSelect,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    Truncate,
    Update,
    UpdateMany,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    infer_projected_types,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import NewRef, OldRef, TuplePostTarget, build_tuple_post_target
from pgdorm.query._compile._compile_cte import (
    collect_unbound_ctes,
    compile_set_op_body,
    has_any_cte,
    render_cte_list,
)
from pgdorm.query._compile._compile_dml import (
    compile_delete_body,
    compile_truncate_body,
    compile_update_body,
    compile_update_many_body,
    render_returning_clause,
)
from pgdorm.query._compile._compile_insert import compile_insert_body, compile_insert_many_body
from pgdorm.query._compile._compile_merge import compile_merge_body, merge_alias_map
from pgdorm.query._compile._compile_select import compile_select_body
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._writer import SqlWriter


def _render_select(writer: SqlWriter, stmt: Select[object], exists_mode: bool) -> str:
    return compile_select_body(writer, stmt, exists_mode=exists_mode)


def _render_set_op(writer: SqlWriter, stmt: SetOp[object], _exists_mode: bool) -> str:
    return compile_set_op_body(writer, stmt, render_stmt_recursive)


def _render_with_query(
    writer: SqlWriter, stmt: WithQuery[object] | WriteWithQuery[object], exists_mode: bool
) -> str:
    cte_sql = render_cte_list(writer, stmt.ctes, render_stmt_recursive)
    body_sql = render_stmt_recursive(writer, stmt.query, exists_mode)
    return f"{cte_sql}\n{body_sql}"


def _render_insert(writer: SqlWriter, stmt: Insert[object], _exists_mode: bool) -> str:
    return compile_insert_body(writer, stmt, render_stmt_recursive, has_returning=False)


def _render_insert_many(writer: SqlWriter, stmt: InsertMany[object], _exists_mode: bool) -> str:
    return compile_insert_many_body(writer, stmt, has_returning=False)


def _render_update(writer: SqlWriter, stmt: Update[object], _exists_mode: bool) -> str:
    return compile_update_body(writer, stmt)


def _render_update_many(writer: SqlWriter, stmt: UpdateMany[object], _exists_mode: bool) -> str:
    return compile_update_many_body(writer, stmt)


def _render_delete(writer: SqlWriter, stmt: Delete[object], _exists_mode: bool) -> str:
    return compile_delete_body(writer, stmt)


def _render_truncate(writer: SqlWriter, stmt: Truncate[object], _exists_mode: bool) -> str:
    return compile_truncate_body(writer, stmt)


def _render_merge(writer: SqlWriter, stmt: Merge[object, object], _exists_mode: bool) -> str:
    return compile_merge_body(writer, stmt, render_stmt_recursive)


def _render_returning_insert(
    writer: SqlWriter, inner: Insert[object], ret: Returning[object]
) -> str:
    body = compile_insert_body(writer, inner, render_stmt_recursive, has_returning=True)
    return f"{body}\n{render_returning_clause(writer, ret)}"


def _render_returning_insert_many(
    writer: SqlWriter, inner: InsertMany[object], ret: Returning[object]
) -> str:
    body = compile_insert_many_body(writer, inner, has_returning=True)
    return f"{body}\n{render_returning_clause(writer, ret)}"


def _render_returning_merge(
    writer: SqlWriter, inner: Merge[object, object], ret: Returning[object]
) -> str:
    body = compile_merge_body(writer, inner, render_stmt_recursive)
    ret_sql = render_returning_clause(
        writer,
        ret,
        qualify_target_as="t",
        source_alias_map=merge_alias_map(inner),
    )
    return f"{body}\n{ret_sql}"


_RETURNING_INNER_RENDERERS: dict[type[object], Callable[..., str]] = {
    Insert: _render_returning_insert,
    InsertFromSelect: _render_returning_insert,
    InsertMany: _render_returning_insert_many,
    Merge: _render_returning_merge,
}


def _render_returning_stmt(writer: SqlWriter, ret: Returning[object], _exists_mode: bool) -> str:
    inner = ret.stmt
    special = _RETURNING_INNER_RENDERERS.get(type(inner))
    if special is not None:
        return special(writer, inner, ret)
    body = render_stmt_recursive(writer, inner, False)
    return f"{body}\n{render_returning_clause(writer, ret)}"


_STMT_RENDERERS: dict[type[object], Callable[..., str]] = {
    Select: _render_select,
    FuncSelect: _render_select,
    SetOp: _render_set_op,
    WithQuery: _render_with_query,
    WriteWithQuery: _render_with_query,
    Insert: _render_insert,
    InsertFromSelect: _render_insert,
    InsertMany: _render_insert_many,
    Update: _render_update,
    UpdateMany: _render_update_many,
    Delete: _render_delete,
    Truncate: _render_truncate,
    Merge: _render_merge,
    Returning: _render_returning_stmt,
}


def render_stmt_recursive(writer: SqlWriter, stmt: Executable[object], exists_mode: bool) -> str:
    """Recursively render any AST statement node into canonical PostgreSQL SQL."""
    fn = _STMT_RENDERERS.get(type(stmt))
    if fn is not None:
        return fn(writer, stmt, exists_mode)
    raise TypeError(f"Unsupported statement type for compilation: {type(stmt).__name__}")


def _unwrap_explicit_ctes(
    stmt: Executable[object],
) -> tuple[
    list[Cte | WriteCte | RecursiveCte],
    set[str],
    dict[str, Cte | WriteCte | RecursiveCte],
    Executable[object],
]:
    explicit_ctes: list[Cte | WriteCte | RecursiveCte] = []
    bound_names: set[str] = set()
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte] = {}
    main_stmt = stmt
    while isinstance(main_stmt, (WithQuery, WriteWithQuery)):
        for c in main_stmt.ctes:
            if c.name in seen_by_name and seen_by_name[c.name] is not c:
                raise QueryBuildError(f"Duplicate CTE name '{c.name}'")
            if c.name not in bound_names:
                explicit_ctes.append(c)
                bound_names.add(c.name)
                seen_by_name[c.name] = c
        main_stmt = main_stmt.query
    return explicit_ctes, bound_names, seen_by_name, main_stmt


def _collect_all_ctes(
    stmt: Executable[object],
) -> tuple[list[Cte | WriteCte | RecursiveCte], Executable[object]]:
    if not isinstance(stmt, (WithQuery, WriteWithQuery)) and not has_any_cte(stmt):
        return [], stmt
    explicit_ctes, bound_names, seen_by_name, main_stmt = _unwrap_explicit_ctes(stmt)
    hoisted: list[Cte | RecursiveCte] = []
    for c in explicit_ctes:
        if isinstance(c, (Cte, WriteCte)):
            collect_unbound_ctes(c.query, bound_names, hoisted, seen_by_name=seen_by_name)
        else:
            collect_unbound_ctes(c.base, bound_names, hoisted, seen_by_name=seen_by_name)
            collect_unbound_ctes(c.step, bound_names, hoisted, seen_by_name=seen_by_name)
    collect_unbound_ctes(main_stmt, bound_names, hoisted, seen_by_name=seen_by_name)
    return [*hoisted, *explicit_ctes], main_stmt


def _is_text_result_type(pg_type: str) -> bool:
    if pg_type.startswith("custom:"):
        return True
    info = PgType.parse(pg_type)
    if info.oid == 0 or info.canonical.startswith("custom:"):
        return True
    return (
        info.is_array
        and info.elem_type is not None
        and (info.elem_type.startswith("custom:") or info.elem_type in ("point", "box"))
    )


def _compute_result_formats(stmt: Executable[object]) -> list[int]:
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        return _compute_result_formats(stmt.query)
    if isinstance(stmt, SetOp):
        return _compute_result_formats(stmt.left)
    if not isinstance(stmt, (Select, Returning)):
        return []
    proj_types = infer_projected_types(stmt)
    if not proj_types:
        return []
    fmts = [0 if _is_text_result_type(t) else 1 for t in proj_types]
    return fmts if 0 in fmts else []


def _merge_with_clauses(cte_sql: str, body_sql: str) -> str:
    if body_sql.startswith("WITH RECURSIVE "):
        if not cte_sql.startswith("WITH RECURSIVE "):
            cte_sql = f"WITH RECURSIVE {cte_sql.removeprefix('WITH ')}"
        return f"{cte_sql},\n{body_sql.removeprefix('WITH RECURSIVE ')}"
    if body_sql.startswith("WITH "):
        return f"{cte_sql},\n{body_sql.removeprefix('WITH ')}"
    return f"{cte_sql}\n{body_sql}"


def _sanitize_op_tag(tag: str) -> str:
    clean = tag.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    while "/*" in clean or "*/" in clean:
        clean = clean.replace("/*", "_").replace("*/", "_")
    return clean.strip()


def _col_owner_table_name(col: ColBase) -> str:
    meta = TableInfo.try_of(col.owner)
    return meta.table if meta is not None and meta.table else "col"


def compile_ast_statement(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
    is_template: bool = False,
    bound_values: dict[str, object] | None = None,
) -> CompiledQuery:
    """Compile a concrete AST statement into a `CompiledQuery`."""
    writer = SqlWriter(
        search_path=search_path,
        is_template=is_template,
        bound_values=bound_values,
        subquery_renderer=render_stmt_recursive,
    )
    all_ctes, main_stmt = _collect_all_ctes(stmt)
    if all_ctes:
        cte_sql = render_cte_list(writer, all_ctes, render_stmt_recursive)
        body_sql = render_stmt_recursive(writer, main_stmt, False)
        sql = _merge_with_clauses(cte_sql, body_sql)
    else:
        sql = render_stmt_recursive(writer, main_stmt, False)
    op_tag = _sanitize_op_tag(stmt.op_tag) if stmt.op_tag is not None else None
    timeout_ms = stmt.timeout_ms
    unprobeable_ack = stmt.unprobeable_ack_reason
    if op_tag is not None:
        sql = f"{sql}\n/* op:{op_tag} */"
    param_types = tuple(writer.param_types)
    custom_tags = tuple(writer.custom_tags)
    param_names = tuple(writer.param_names)
    shape = compute_shape_hash(sql, param_types, custom_tags=custom_tags)
    has_template_slots = is_template or (bound_values is None and any(param_names))
    return CompiledQuery(
        sql=sql,
        params=tuple(writer.params),
        param_types=param_types,
        param_oids=tuple(writer.param_oids),
        shape_hash=shape,
        op_tag=op_tag,
        cacheable=True,
        requires_pg19=writer.requires_pg19,
        timeout_ms=timeout_ms,
        search_path=search_path,
        stmt_ast=stmt,
        unprobeable_ack_reason=unprobeable_ack,
        param_names=param_names,
        param_raw_types=tuple(writer.param_raw_types),
        param_binders=tuple(writer.param_binders),
        custom_tags=custom_tags,
        is_template=has_template_slots,
        result_formats=_compute_result_formats(stmt),
    )


def target_table_of(stmt: Executable[object]) -> type[Table] | None:
    """Return the target `Table` class of a DML statement."""
    if isinstance(stmt, Returning):
        return target_table_of(stmt.stmt)
    if isinstance(stmt, WriteWithQuery):
        return target_table_of(stmt.query)
    if isinstance(stmt, (Insert, InsertMany, Update, UpdateMany, Delete, Truncate, Merge)):
        return stmt.table
    return None


def _select_source_tables(stmt: Select[object]) -> dict[str, type[Table | TypeTable]]:
    out: dict[str, type[Table | TypeTable]] = {}
    if stmt.source is not None and is_concrete_table(stmt.source):
        tbl = unwrap_table_cls(stmt.source)
        out[source_alias_name(stmt.source)] = tbl
        out[tbl.__pg_meta__.table] = tbl
    for j in stmt.joins:
        if is_concrete_table(j.target):
            tbl = unwrap_table_cls(j.target)
            out[source_alias_name(j.target)] = tbl
            out[tbl.__pg_meta__.table] = tbl
    return out


def _select_hydration_target(stmt: Select[object]) -> object | None:
    if stmt.explicit_columns:
        return _tuple_post_for_items(stmt.explicit_columns, _select_source_tables(stmt))
    if stmt.source is not None and is_concrete_table(stmt.source):
        return unwrap_table_cls(stmt.source)
    return None


def _returning_hydration_target(stmt: Returning[object]) -> object | None:
    if len(stmt.returning_items) == 1 and is_concrete_table(stmt.returning_items[0]):
        return unwrap_table_cls(stmt.returning_items[0])
    tbl_map: dict[str, type[Table | TypeTable]] = {}
    inner_tbl = target_table_of(stmt.stmt)
    if inner_tbl is not None and is_concrete_table(inner_tbl):
        tbl_map[inner_tbl.__pg_meta__.table] = inner_tbl
    return _tuple_post_for_items(stmt.returning_items, tbl_map)


def _setop_hydration_target(stmt: SetOp[object]) -> object | None:
    left_h = ast_hydration_target(stmt.left)
    right_h = ast_hydration_target(stmt.right)
    if left_h is right_h:
        return left_h
    if (
        isinstance(left_h, TuplePostTarget)
        and isinstance(right_h, TuplePostTarget)
        and left_h.__pg_tuple_post__ == right_h.__pg_tuple_post__
    ):
        return left_h
    return None


def _with_hydration_target(stmt: WithQuery[object] | WriteWithQuery[object]) -> object | None:
    return ast_hydration_target(stmt.query)


_HYDRATION_HANDLERS: dict[type[object], Callable[..., object | None]] = {
    Select: _select_hydration_target,
    FuncSelect: _select_hydration_target,
    SetOp: _setop_hydration_target,
    WithQuery: _with_hydration_target,
    WriteWithQuery: _with_hydration_target,
    Returning: _returning_hydration_target,
}


def ast_hydration_target(stmt: Executable[object]) -> object | None:
    """Resolve runtime hydration target for a concrete AST statement."""
    if (
        isinstance(stmt, (Select, SetOp, WithQuery, WriteWithQuery, Returning))
        and stmt.into_target is not None
    ):
        return stmt.into_target
    handler = _HYDRATION_HANDLERS.get(type(stmt))
    return handler(stmt) if handler is not None else None


def _resolve_aliased_col(
    item: AliasedExpr[object], source_tables: dict[str, type[Table | TypeTable]]
) -> ColBase | None:
    if isinstance(item.node, ColNode) and item.node.table is not None:
        tbl = source_tables.get(item.node.table)
        if tbl is not None:
            return tbl.__pg_meta__.columns.get(item.node.name)
    return None


def _tuple_post_for_items(
    items: tuple[object, ...],
    source_tables: dict[str, type[Table | TypeTable]] | None = None,
) -> object | None:
    tbl_map = source_tables or {}
    specs: list[tuple[ColBase | None, str]] = []
    for item in items:
        if isinstance(item, ColBase):
            specs.append((item, f"{_col_owner_table_name(item)}.{item.name}"))
        elif isinstance(item, (OldRef, NewRef)):
            col = item.col
            specs.append((col, f"{_col_owner_table_name(col)}.{col.name}"))
        elif isinstance(item, AliasedExpr):
            inner_col = _resolve_aliased_col(item, tbl_map)
            if isinstance(inner_col, ColBase):
                specs.append((inner_col, f"{_col_owner_table_name(inner_col)}.{inner_col.name}"))
            else:
                specs.append((None, ""))
        else:
            specs.append((None, ""))
    return build_tuple_post_target(specs)
