"""Core AST-to-`CompiledQuery` compiler and hydration-target resolver (below `_prepare.py`)."""

from collections.abc import Callable

from pgdorm.model import AliasedExpr, ColBase, ColNode, PgType, Table, TypeTable
from pgdorm.query._ast import (
    Cte,
    Delete,
    Insert,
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
from pgdorm.query._clauses import NewRef, OldRef, build_tuple_post_target
from pgdorm.query._compile._compile_dml import (
    compile_delete_body,
    compile_insert_body,
    compile_insert_many_body,
    compile_truncate_body,
    compile_update_body,
    compile_update_many_body,
    render_returning_clause,
)
from pgdorm.query._compile._compile_merge import compile_merge_body, merge_alias_map
from pgdorm.query._compile._compile_select import (
    collect_unbound_ctes,
    compile_select_body,
    compile_set_op_body,
    render_cte_list,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._writer import SqlWriter


def _render_with_query(writer: SqlWriter, stmt: object, exists_mode: bool) -> str:
    assert isinstance(stmt, (WithQuery, WriteWithQuery))
    cte_sql = render_cte_list(writer, stmt.ctes, render_stmt_recursive)
    body_sql = render_stmt_recursive(writer, stmt.query, exists_mode)
    return f"{cte_sql}\n{body_sql}"


def _render_returning_stmt(writer: SqlWriter, ret: Returning[object]) -> str:
    inner = ret.stmt
    if isinstance(inner, Insert):
        body = compile_insert_body(writer, inner, render_stmt_recursive, has_returning=True)
        return f"{body}\n{render_returning_clause(writer, ret)}"
    if isinstance(inner, InsertMany):
        body = compile_insert_many_body(writer, inner, has_returning=True)
        return f"{body}\n{render_returning_clause(writer, ret)}"
    if isinstance(inner, Merge):
        body = compile_merge_body(writer, inner, render_stmt_recursive)
        ret_sql = render_returning_clause(
            writer,
            ret,
            qualify_target_as="t",
            source_alias_map=merge_alias_map(inner),
        )
        return f"{body}\n{ret_sql}"
    body = render_stmt_recursive(writer, inner, False)
    return f"{body}\n{render_returning_clause(writer, ret)}"


_STMT_RENDERERS: dict[type[object], Callable[[SqlWriter, object, bool], str]] = {
    Select: lambda w, s, ex: compile_select_body(w, s, exists_mode=ex),  # ty: ignore[invalid-argument-type]
    SetOp: lambda w, s, _ex: compile_set_op_body(w, s, render_stmt_recursive),  # ty: ignore[invalid-argument-type]
    WithQuery: _render_with_query,
    WriteWithQuery: _render_with_query,
    Insert: lambda w, s, _ex: compile_insert_body(w, s, render_stmt_recursive, has_returning=False),  # ty: ignore[invalid-argument-type]
    InsertMany: lambda w, s, _ex: compile_insert_many_body(w, s, has_returning=False),  # ty: ignore[invalid-argument-type]
    Update: lambda w, s, _ex: compile_update_body(w, s),  # ty: ignore[invalid-argument-type]
    UpdateMany: lambda w, s, _ex: compile_update_many_body(w, s),  # ty: ignore[invalid-argument-type]
    Delete: lambda w, s, _ex: compile_delete_body(w, s),  # ty: ignore[invalid-argument-type]
    Truncate: lambda w, s, _ex: compile_truncate_body(w, s),  # ty: ignore[invalid-argument-type]
    Merge: lambda w, s, _ex: compile_merge_body(w, s, render_stmt_recursive),  # ty: ignore[invalid-argument-type]
    Returning: lambda w, s, _ex: _render_returning_stmt(w, s),  # ty: ignore[invalid-argument-type]
}


def render_stmt_recursive(writer: SqlWriter, stmt: object, exists_mode: bool) -> str:
    """Recursively render any AST statement node into canonical PostgreSQL SQL."""
    for cls, fn in _STMT_RENDERERS.items():
        if isinstance(stmt, cls):
            return fn(writer, stmt, exists_mode)
    raise TypeError(f"Unsupported statement type for compilation: {type(stmt).__name__}")


def _collect_all_ctes(
    stmt: object,
) -> tuple[list[Cte | WriteCte | RecursiveCte], object]:
    explicit_ctes: list[Cte | WriteCte | RecursiveCte] = []
    bound_names: set[str] = set()
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte] = {}
    main_stmt = stmt
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        for c in stmt.ctes:
            explicit_ctes.append(c)
            bound_names.add(c.name)
            seen_by_name[c.name] = c
        main_stmt = stmt.query
    hoisted: list[Cte | RecursiveCte] = []
    for c in explicit_ctes:
        if isinstance(c, (Cte, WriteCte)):
            collect_unbound_ctes(c.query, bound_names, hoisted, seen_by_name=seen_by_name)
        elif isinstance(c, RecursiveCte):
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


def _compute_result_formats(stmt: object) -> list[int]:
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
    if body_sql.startswith("WITH "):
        return f"{cte_sql},\n{body_sql.removeprefix('WITH ')}"
    return f"{cte_sql}\n{body_sql}"


def _sanitize_op_tag(tag: str) -> str:
    clean = tag.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    while "/*" in clean or "*/" in clean:
        clean = clean.replace("/*", "_").replace("*/", "_")
    return clean.strip()


def compile_ast_statement(
    stmt: object,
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
    op_tag: str | None = getattr(stmt, "op_tag", None)
    if op_tag is not None:
        safe_tag = _sanitize_op_tag(op_tag)
        sql = f"{sql}\n/* op:{safe_tag} */"
    param_types = tuple(writer.param_types)
    custom_tags = tuple(writer.custom_tags)
    shape = compute_shape_hash(sql, param_types, custom_tags=custom_tags)
    return CompiledQuery(
        sql=sql,
        params=tuple(writer.params),
        param_types=param_types,
        param_oids=tuple(writer.param_oids),
        shape_hash=shape,
        op_tag=op_tag,
        cacheable=True,
        requires_pg19=writer.requires_pg19,
        timeout_ms=getattr(stmt, "timeout_ms", None),
        search_path=search_path,
        stmt_ast=stmt,
        unprobeable_ack_reason=getattr(stmt, "unprobeable_ack_reason", None),
        param_names=tuple(writer.param_names),
        param_binders=tuple(writer.param_binders),
        custom_tags=custom_tags,
        result_formats=_compute_result_formats(stmt),
    )


def target_table_of(stmt: object) -> type[Table] | None:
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
        out[str(getattr(tbl, "__pg_table__", ""))] = tbl
    for j in stmt.joins:
        if is_concrete_table(j.target):
            tbl = unwrap_table_cls(j.target)
            out[source_alias_name(j.target)] = tbl
            out[str(getattr(tbl, "__pg_table__", ""))] = tbl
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
    inner_tbl = getattr(stmt.stmt, "table", None)
    if inner_tbl is not None and is_concrete_table(inner_tbl):
        tbl = unwrap_table_cls(inner_tbl)
        tbl_map[str(getattr(tbl, "__pg_table__", ""))] = tbl
    return _tuple_post_for_items(stmt.returning_items, tbl_map)


def _setop_hydration_target(stmt: SetOp[object]) -> object | None:
    left_h = ast_hydration_target(stmt.left)
    right_h = ast_hydration_target(stmt.right)
    if left_h is right_h:
        return left_h
    lp = getattr(left_h, "__pg_tuple_post__", None)
    return left_h if lp is not None and lp == getattr(right_h, "__pg_tuple_post__", None) else None


def ast_hydration_target(stmt: object) -> object | None:
    """Resolve runtime hydration target for a concrete AST statement."""
    into = getattr(stmt, "into_target", None)
    if into is not None:
        return into
    if isinstance(stmt, Select):
        return _select_hydration_target(stmt)
    if isinstance(stmt, SetOp):
        return _setop_hydration_target(stmt)
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        return ast_hydration_target(stmt.query)
    if isinstance(stmt, Returning):
        return _returning_hydration_target(stmt)
    return None


def _resolve_aliased_col(
    item: AliasedExpr[object], source_tables: dict[str, type[Table | TypeTable]]
) -> ColBase | None:
    if isinstance(item._col_ref, ColBase):
        return item._col_ref
    if isinstance(item.node, ColNode) and item.node.table is not None:
        tbl = source_tables.get(item.node.table)
        if tbl is not None:
            col = getattr(tbl, "__pg_columns__", {}).get(item.node.name)
            if isinstance(col, ColBase):
                return col
    return None


def _tuple_post_for_items(
    items: tuple[object, ...],
    source_tables: dict[str, type[Table | TypeTable]] | None = None,
) -> object | None:
    tbl_map = source_tables or {}
    specs: list[tuple[ColBase | None, str]] = []
    for item in items:
        if isinstance(item, ColBase):
            tbl_name = getattr(getattr(item, "owner", None), "__pg_table__", "col")
            specs.append((item, f"{tbl_name}.{item.name}"))
        elif isinstance(item, (OldRef, NewRef)):
            col = item.col
            tbl_name = getattr(getattr(col, "owner", None), "__pg_table__", "col")
            specs.append((col, f"{tbl_name}.{col.name}"))
        elif isinstance(item, AliasedExpr):
            inner_col = _resolve_aliased_col(item, tbl_map)
            if isinstance(inner_col, ColBase):
                tbl_name = getattr(getattr(inner_col, "owner", None), "__pg_table__", "col")
                specs.append((inner_col, f"{tbl_name}.{inner_col.name}"))
            else:
                specs.append((None, ""))
        else:
            specs.append((None, ""))
    return build_tuple_post_target(specs)
