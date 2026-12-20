"""Pure-stdlib pgdorm ORM query, context-scope, and escape-hatch body extractor."""

import ast

from pgdorm.codegraph._extract._py_orm_enrich import (
    attr_dotted,
    is_pgdorm_leaf,
    kw_str,
    orm_edge,
    resolve_dotted,
    resolve_target,
)
from pgdorm.codegraph._extract._py_orm_exec import (
    EXEC_READ_METHODS,
    EXEC_WRITE_METHODS,
    OrmBodyContext,
    emit_insert_many_col_writes,
    emit_table_kw_writes,
    handle_exec_read_method,
    handle_exec_write_method,
    is_known_table_ref,
    record_assigned_table,
    seed_param_var_tables,
)
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, ProvenanceKind

__all__ = ["OrmBodyContext", "extract_body_orm_edges"]

_READ_FUNCS: frozenset[str] = frozenset({"select", "select_expr"})
_WRITE_FUNCS: frozenset[str] = frozenset({"insert", "insert_many", "update", "delete", "merge"})
_READ_CHAIN_METHODS: frozenset[str] = frozenset({"join", "left_join", "from_", "include"})
_READ_CLAUSE_METHODS: frozenset[str] = frozenset(
    {
        "columns",
        "where",
        "order_by",
        "group_by",
        "having",
        "returning",
        "on",
        "join",
        "left_join",
        "include",
        "distinct_on",
        "using",
        "on_conflict_do_update",
        "on_conflict_do_nothing",
    }
)
_WRITE_COL_METHODS: frozenset[str] = frozenset({"set", "values", "on_conflict_do_update"})
_ON_CONFLICT_SKIP_KWS: frozenset[str] = frozenset({"by_name", "exclude", "where"})
_ESCAPE_HATCH_METHODS: frozenset[str] = frozenset({"allow_seq_scan", "allow_unprobeable"})
_ESCAPE_HATCH_FUNCS: frozenset[str] = frozenset({"run_external_sql_tx"})


def _detect_with_context_kind(item: ast.withitem, aliases: dict[str, str]) -> str | None:
    expr = item.context_expr
    if not isinstance(expr, ast.Call):
        return None
    dotted = attr_dotted(expr.func)
    if dotted is None:
        return None
    resolved = resolve_dotted(dotted, aliases)
    leaf = resolved.rsplit(".", maxsplit=1)[-1]
    if leaf in ("transaction", "savepoint"):
        return "transaction"
    if leaf == "pipeline":
        return "pipeline"
    if leaf == "with_rls":
        return "rls"
    return None


def _detect_param_context(node: ast.FunctionDef | ast.AsyncFunctionDef | None) -> str:
    if node is None:
        return ""
    all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    for arg in all_args:
        if arg.annotation is None:
            continue
        ann = ast.unparse(arg.annotation)
        if "Transaction" in ann:
            return "transaction"
        if "Pipeline" in ann:
            return "pipeline"
    return ""


def _first_table_arg(call: ast.Call, ctx: OrmBodyContext) -> str | None:
    if not call.args:
        return None
    arg = call.args[0]
    dotted = attr_dotted(arg.func) if isinstance(arg, ast.Call) else attr_dotted(arg)
    if dotted is None:
        return None
    return resolve_target(dotted, ctx.aliases, ctx.local_keys)


def _root_query_table(call: ast.Call, ctx: OrmBodyContext) -> str | None:
    cur: ast.expr = call
    while isinstance(cur, ast.Call):
        dotted = attr_dotted(cur.func)
        if dotted is not None and is_pgdorm_leaf(dotted, ctx.aliases, _WRITE_FUNCS | _READ_FUNCS):
            return _first_table_arg(cur, ctx)
        if isinstance(cur.func, ast.Attribute):
            cur = cur.func.value
        else:
            break
    return None


def _emit_read_columns(expr: ast.AST, ctx: OrmBodyContext, edges: list[ExtractedEdge]) -> None:
    for sub in ast.walk(expr):
        if not isinstance(sub, ast.Attribute):
            continue
        if sub.attr.startswith("_") or sub.attr.isupper():
            continue
        owner = attr_dotted(sub.value)
        if owner is None or not is_known_table_ref(owner, ctx):
            continue
        tbl_key = resolve_target(owner, ctx.aliases, ctx.local_keys)
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                f"{tbl_key}.{sub.attr}",
                EdgeKind.READS_COLUMN,
                sub.lineno,
                confidence=85,
            )
        )


def _handle_query_arg(
    arg: ast.expr,
    leaf: str,
    edge_kind: EdgeKind,
    detail: str,
    line: int,
    ctx: OrmBodyContext,
    edges: list[ExtractedEdge],
) -> None:
    if isinstance(arg, ast.Call) and leaf == "insert":
        if (ctor := attr_dotted(arg.func)) is not None:
            tbl_key = resolve_target(ctor, ctx.aliases, ctx.local_keys)
            edges.append(
                orm_edge(ctx.file_path, ctx.scope_key, tbl_key, edge_kind, line, detail=detail)
            )
            emit_table_kw_writes(arg, tbl_key, ctx, edges)
        return
    if (dotted := attr_dotted(arg)) is None:
        return
    if "." in dotted:
        owner, col = dotted.rsplit(".", maxsplit=1)
        if owner and owner[0].isupper() and not col.startswith("_"):
            tbl_key = resolve_target(owner, ctx.aliases, ctx.local_keys)
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, f"{tbl_key}.{col}", EdgeKind.READS_COLUMN,
                    line, confidence=85,
                )
            )  # fmt: skip
            return
    tbl_key = resolve_target(dotted, ctx.aliases, ctx.local_keys)
    edges.append(orm_edge(ctx.file_path, ctx.scope_key, tbl_key, edge_kind, line, detail=detail))


def _handle_query_func_call(
    call: ast.Call,
    leaf: str,
    ctx: OrmBodyContext,
    scope_ctx: str,
    edges: list[ExtractedEdge],
) -> None:
    is_write = leaf in _WRITE_FUNCS
    edge_kind = EdgeKind.WRITES_TABLE if is_write else EdgeKind.READS_TABLE
    detail = scope_ctx if is_write else ""
    target_args = call.args[:1] if leaf == "insert_many" else call.args
    for arg in target_args:
        _handle_query_arg(arg, leaf, edge_kind, detail, call.lineno, ctx, edges)
    if leaf == "insert_many":
        emit_insert_many_col_writes(call, ctx, edges)
    if leaf in _READ_FUNCS:
        for arg in call.args:
            _emit_read_columns(arg, ctx, edges)


def _emit_chain_table_read(call: ast.Call, ctx: OrmBodyContext, edges: list[ExtractedEdge]) -> None:
    targets: list[ast.expr] = [call.args[0]] if call.args else []
    for kw in call.keywords:
        if kw.arg == "through":
            targets.append(kw.value)
    for expr in targets:
        if (dotted := attr_dotted(expr)) is not None and is_known_table_ref(dotted, ctx):
            tbl_key = resolve_target(dotted, ctx.aliases, ctx.local_keys)
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.READS_TABLE, call.lineno,
                    confidence=85,
                )
            )  # fmt: skip


def _emit_escape_hatch_method(
    call: ast.Call, method: str, ctx: OrmBodyContext, edges: list[ExtractedEdge]
) -> None:
    reason = kw_str(call, "reason")
    if (
        not reason
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
    ):
        reason = call.args[0].value
    edges.append(
        orm_edge(
            ctx.file_path, ctx.scope_key, f"hatch:{method}", EdgeKind.USES_ESCAPE_HATCH,
            call.lineno, detail=reason or method,
        )
    )  # fmt: skip


def _emit_clause_reads(call: ast.Call, ctx: OrmBodyContext, edges: list[ExtractedEdge]) -> None:
    for arg in call.args:
        _emit_read_columns(arg, ctx, edges)
    for kw in call.keywords:
        _emit_read_columns(kw.value, ctx, edges)


def _emit_write_col_chain(
    call: ast.Call, method: str, ctx: OrmBodyContext, edges: list[ExtractedEdge]
) -> None:
    if (tbl_key := _root_query_table(call, ctx)) is None:
        return
    skip = _ON_CONFLICT_SKIP_KWS if method == "on_conflict_do_update" else frozenset()
    emit_table_kw_writes(call, tbl_key, ctx, edges, skip_kws=skip)
    if method == "values" and call.args and isinstance(call.args[0], ast.Call):
        ctor = attr_dotted(call.args[0].func)
        if ctor is not None and is_known_table_ref(ctor, ctx):
            emit_table_kw_writes(call.args[0], tbl_key, ctx, edges)
    if method == "set":
        for kw in call.keywords:
            _emit_read_columns(kw.value, ctx, edges)


def _handle_chain_method(
    call: ast.Call,
    method: str,
    ctx: OrmBodyContext,
    scope_ctx: str,
    edges: list[ExtractedEdge],
) -> None:
    if method in EXEC_WRITE_METHODS:
        handle_exec_write_method(call, method, ctx, scope_ctx, edges)
    if method in EXEC_READ_METHODS:
        handle_exec_read_method(call, ctx, edges)
    if method in _READ_CHAIN_METHODS:
        _emit_chain_table_read(call, ctx, edges)
    if method in _READ_CLAUSE_METHODS:
        _emit_clause_reads(call, ctx, edges)
    if method in _WRITE_COL_METHODS:
        _emit_write_col_chain(call, method, ctx, edges)
    if method in _ESCAPE_HATCH_METHODS:
        _emit_escape_hatch_method(call, method, ctx, edges)


def _inspect_call_node(
    call: ast.Call,
    ctx: OrmBodyContext,
    scope_ctx: str,
    edges: list[ExtractedEdge],
) -> None:
    dotted = attr_dotted(call.func)
    if (leaf := is_pgdorm_leaf(dotted, ctx.aliases, _READ_FUNCS | _WRITE_FUNCS)) is not None:
        _handle_query_func_call(call, leaf, ctx, scope_ctx, edges)
        return
    if is_pgdorm_leaf(dotted, ctx.aliases, _ESCAPE_HATCH_FUNCS) is not None or (
        dotted is not None and dotted.rsplit(".", maxsplit=1)[-1] in _ESCAPE_HATCH_FUNCS
    ):
        reason = kw_str(call, "reason") or "run_external_sql_tx"
        edges.append(
            orm_edge(
                ctx.file_path, ctx.scope_key, "hatch:run_external_sql_tx",
                EdgeKind.USES_ESCAPE_HATCH, call.lineno, detail=reason,
            )
        )  # fmt: skip
        return
    if isinstance(call.func, ast.Attribute):
        _handle_chain_method(call, call.func.attr, ctx, scope_ctx, edges)
        return
    if isinstance(call.func, ast.Name) and call.keywords and is_known_table_ref(call.func.id, ctx):
        emit_table_kw_writes(
            call, resolve_target(call.func.id, ctx.aliases, ctx.local_keys), ctx, edges
        )


def _walk_expr_calls(
    node: ast.AST, ctx: OrmBodyContext, scope_ctx: str, edges: list[ExtractedEdge]
) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            _inspect_call_node(sub, ctx, scope_ctx, edges)


def _walk_with_stmt(
    stmt: ast.With | ast.AsyncWith,
    ctx: OrmBodyContext,
    scope_ctx: str,
    edges: list[ExtractedEdge],
) -> None:
    next_ctx = scope_ctx
    for item in stmt.items:
        if (ctx_kind := _detect_with_context_kind(item, ctx.aliases)) is not None:
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, f"ctx:{ctx_kind}",
                    EdgeKind.WITHIN_CONTEXT, stmt.lineno, detail=ctx_kind,
                )
            )  # fmt: skip
            if ctx_kind == "transaction":
                next_ctx = "transaction"
            elif ctx_kind == "pipeline" and next_ctx != "transaction":
                next_ctx = "pipeline"
        _walk_expr_calls(item.context_expr, ctx, scope_ctx, edges)
    for inner in stmt.body:
        _walk_stmt_orm(inner, ctx, next_ctx, edges)


def _walk_stmt_orm(
    stmt: ast.stmt,
    ctx: OrmBodyContext,
    scope_ctx: str,
    edges: list[ExtractedEdge],
) -> None:
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        _walk_with_stmt(stmt, ctx, scope_ctx, edges)
        return
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        record_assigned_table(stmt, ctx)
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            _walk_stmt_orm(child, ctx, scope_ctx, edges)
        else:
            _walk_expr_calls(child, ctx, scope_ctx, edges)


def extract_body_orm_edges(
    body: list[ast.stmt],
    *,
    ctx: OrmBodyContext,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
) -> list[ExtractedEdge]:
    """Extract pgdorm read/write table & column edges, context scopes, and escape hatches."""
    edges: list[ExtractedEdge] = []
    seed_param_var_tables(func_node, ctx)
    scope_ctx = _detect_param_context(func_node)
    if scope_ctx and func_node is not None:
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                f"ctx:{scope_ctx}",
                EdgeKind.WITHIN_CONTEXT,
                func_node.lineno,
                provenance_id=ProvenanceKind.TYPE_RESOLVED,
                confidence=85,
                detail=scope_ctx,
            )
        )
    for stmt in body:
        _walk_stmt_orm(stmt, ctx, scope_ctx, edges)
    return edges
