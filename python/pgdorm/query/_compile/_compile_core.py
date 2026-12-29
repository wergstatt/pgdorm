"""Core AST-to-`CompiledQuery` compiler and hydration-target resolver (below `_prepare.py`)."""

from collections.abc import Callable, Sequence

from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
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
    is_concrete_table,
    item_projected_entry,
    item_source_col,
    source_alias_name,
    source_projected_entries,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    FlatIntoTarget,
    NestedIntoTarget,
    TuplePostTarget,
    build_tuple_post_target,
    extract_row_model_field_specs,
    is_row_model_cls,
    split_union_members,
)
from pgdorm.query._compile._compile_cte import (
    collect_unbound_ctes,
    compile_set_op_body,
    format_with_clause,
    has_any_cte,
    render_cte_blocks,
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
from pgdorm.query._compile._compile_select import (
    compile_select_body,
    compile_select_body_with_ctes,
)
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._writer import SqlWriter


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


def _render_with_query(
    writer: SqlWriter, stmt: WithQuery[object] | WriteWithQuery[object], exists_mode: bool
) -> str:
    cte_sql = render_cte_list(writer, stmt.ctes, render_stmt_recursive)
    return f"{cte_sql}\n{render_stmt_recursive(writer, stmt.query, exists_mode)}"


_STMT_RENDERERS: dict[type[object], Callable[..., str]] = {
    Select: lambda w, s, e: compile_select_body(w, s, exists_mode=e),
    FuncSelect: lambda w, s, e: compile_select_body(w, s, exists_mode=e),
    SetOp: lambda w, s, _e: compile_set_op_body(w, s, render_stmt_recursive),
    WithQuery: _render_with_query,
    WriteWithQuery: _render_with_query,
    Insert: lambda w, s, _e: compile_insert_body(w, s, render_stmt_recursive, has_returning=False),
    InsertFromSelect: lambda w, s, _e: compile_insert_body(
        w, s, render_stmt_recursive, has_returning=False
    ),
    InsertMany: lambda w, s, _e: compile_insert_many_body(w, s, has_returning=False),
    Update: lambda w, s, _e: compile_update_body(w, s),
    UpdateMany: lambda w, s, _e: compile_update_many_body(w, s),
    Delete: lambda w, s, _e: compile_delete_body(w, s),
    Truncate: lambda w, s, _e: compile_truncate_body(w, s),
    Merge: lambda w, s, _e: compile_merge_body(w, s, render_stmt_recursive),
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


_TEXT_ONLY_BUILTINS = frozenset({"tsquery", "regconfig", "jsonpath", "int2vector", "oidvector"})
_STR_RESULT_BASES = frozenset(
    (
        "text",
        "varchar",
        "bpchar",
        "char",
        "name",
        "tsvector",
        "tsquery",
        "regconfig",
        "jsonpath",
        "pg_lsn",
        "macaddr",
        "macaddr8",
        "character varying",
        "character",
    )
)


def _is_ext_pg_type(pg_type: str) -> bool:
    return PgType.parse(pg_type).oid == 0


def _is_text_result_type(pg_type: str) -> bool:
    if pg_type.startswith("custom:"):
        return True
    info = PgType.parse(pg_type)
    if info.oid == 0 or info.canonical.startswith("custom:"):
        return True
    if info.canonical.rstrip("[]") in _TEXT_ONLY_BUILTINS:
        return True
    return (
        info.is_array
        and info.elem_type is not None
        and info.elem_type.rstrip("[]") in ("point", "box")
    )


def _collect_node_ext_types(node: ExprNode, out: list[str]) -> bool:
    found, stack = False, [node]
    while stack:
        cur = stack.pop()
        if (nt := cur.node_pg_type()) is not None and _is_ext_pg_type(nt):
            out.append(nt)
            found = True
        stack.extend(cur.children())
    return found


def _is_str_ann(ann: object) -> bool:
    m = split_union_members(ann)
    return str in m and bytes not in m


def _pg_base_is_str(pg_type: str) -> bool:
    return PgType.parse(pg_type).canonical.rstrip("[]").split("(", 1)[0] in _STR_RESULT_BASES


def _is_declared_str(item: object, pg_type: str) -> bool:
    if isinstance(item, ColBase):
        if item.type_decorator is not None and item.pg_type == "bytea":
            return False
        return _pg_base_is_str(item.pg_type) or _is_str_ann(item.py_type)
    if isinstance(item, (ExprBase, AliasedExpr)):
        raw_t = (item.inner if isinstance(item, AliasedExpr) else item)._pg_type
        return raw_t is not None and _pg_base_is_str(raw_t)
    return _pg_base_is_str(pg_type)


def _proj_items_for_stmt(stmt: Executable[object]) -> list[tuple[str | None, str, object]]:
    if isinstance(stmt, Select):
        if stmt.explicit_columns:
            return [(*item_projected_entry(it)[:2], it) for it in stmt.explicit_columns]
        return list(source_projected_entries(stmt.source)) if stmt.source is not None else []
    if not isinstance(stmt, Returning):
        return []
    out: list[tuple[str | None, str, object]] = []
    for it in stmt.returning_items:
        out.extend(
            source_projected_entries(it)
            if is_concrete_table(it)
            else [(*item_projected_entry(it)[:2], it)]
        )
    return out


def _dto_str_names(cls: type[object]) -> set[str]:
    return {f.primary_key for f in extract_row_model_field_specs(cls) if _is_str_ann(f.annotation)}


def _collect_into_str_indices(
    target: object, items: list[tuple[str | None, str, object]], out: list[int]
) -> None:
    if isinstance(target, NestedIntoTarget):
        stack = [target.plan]
        while stack:
            p = stack.pop()
            if is_row_model_cls(p.model_cls):
                names = _dto_str_names(p.model_cls)
                out.extend(sc.col_index for sc in p.scalars if sc.field_name in names)
            stack.extend(c for _, c in p.children)
        return
    cls = target.model_cls if isinstance(target, FlatIntoTarget) else target
    if not isinstance(cls, type) or TableInfo.try_of(cls) is not None or not is_row_model_cls(cls):
        return
    str_names = _dto_str_names(cls)
    out.extend(
        i
        for i, (cn, _, it) in enumerate(items)
        if cn in str_names
        and not (isinstance(it, ColBase) and it.type_decorator and it.pg_type == "bytea")
    )


def _merge_setop_meta(stmt: SetOp[object]) -> tuple[list[int], list[str], list[int]]:
    lf, le, ls = _compute_result_meta(stmt.left)
    rf, re, rs = _compute_result_meta(stmt.right)
    if not lf and not rf:
        return [], [*le, *re], [*ls, *rs]
    width = max(len(lf), len(rf))
    fmts = [
        0 if ((lf[i] if i < len(lf) else 1) == 0 or (rf[i] if i < len(rf) else 1) == 0) else 1
        for i in range(width)
    ]
    return (fmts if 0 in fmts else []), [*le, *re], [*ls, *rs]


def _inspect_proj_item(pg_t: str, item: object, ext_types: list[str]) -> int:
    needs_text = _is_text_result_type(pg_t)
    if _is_ext_pg_type(pg_t):
        ext_types.append(pg_t)
    if isinstance(item, (ExprBase, AliasedExpr)):
        node = item.inner.node if isinstance(item, AliasedExpr) else item.node
        needs_text = _collect_node_ext_types(node, ext_types) or needs_text
    return 0 if needs_text else 1


def _compute_result_meta(stmt: Executable[object]) -> tuple[list[int], list[str], list[int]]:
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        return _compute_result_meta(stmt.query)
    if isinstance(stmt, SetOp):
        return _merge_setop_meta(stmt)
    items = _proj_items_for_stmt(stmt)
    if not items:
        return [], [], []
    ext_types: list[str] = []
    cte_text = False
    if isinstance(stmt, Select) and isinstance(stmt.source, (Cte, RecursiveCte, WriteCte)):
        cte_q = stmt.source.base if isinstance(stmt.source, RecursiveCte) else stmt.source.query
        cte_fmts, cte_exts, _ = _compute_result_meta(cte_q)
        ext_types.extend(cte_exts)
        cte_text = bool(cte_fmts)
    fmts = [_inspect_proj_item(pg_t, it, ext_types) for _, pg_t, it in items]
    if cte_text:
        fmts = [0] * len(items)
    str_cols = [i for i, (_, pg_t, it) in enumerate(items) if _is_declared_str(it, pg_t)]
    if isinstance(stmt, (Select, Returning)) and stmt.into_target is not None:
        _collect_into_str_indices(stmt.into_target, items, str_cols)
    return (fmts if 0 in fmts else []), ext_types, str_cols


def _merge_with_clauses(
    outer_ctes: tuple[bool, Sequence[str]],
    body_ctes: tuple[bool, Sequence[str]],
    body_sql: str,
) -> str:
    blocks = [*outer_ctes[1], *body_ctes[1]]
    return f"{format_with_clause(outer_ctes[0] or body_ctes[0], blocks)}\n{body_sql}"


def _render_main_stmt_and_ctes(
    writer: SqlWriter, stmt: Executable[object]
) -> tuple[bool, list[str], str]:
    if isinstance(stmt, Select) and stmt.includes:
        inc_ctes, body_sql = compile_select_body_with_ctes(writer, stmt)
        return False, inc_ctes, body_sql
    return False, [], render_stmt_recursive(writer, stmt, False)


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
        outer_ctes = render_cte_blocks(writer, all_ctes, render_stmt_recursive)
        body_rec, body_blocks, body_sql = _render_main_stmt_and_ctes(writer, main_stmt)
        sql = _merge_with_clauses(outer_ctes, (body_rec, body_blocks), body_sql)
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
    result_formats, proj_exts, str_cols = _compute_result_meta(stmt)
    param_exts = [
        pt for pt, oid in zip(param_types, writer.param_oids, strict=True) if oid == 0 and pt
    ]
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
        result_formats=result_formats,
        custom_types=tuple(dict.fromkeys((*param_exts, *proj_exts))),
        str_result_cols=tuple(dict.fromkeys(str_cols)),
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
        and left_h.posts == right_h.posts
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
        col = item_source_col(item)
        if col is None and isinstance(item, AliasedExpr):
            col = _resolve_aliased_col(item, tbl_map)
        specs.append(
            (col, f"{_col_owner_table_name(col)}.{col.name}") if col is not None else (None, "")
        )
    return build_tuple_post_target(specs)
