"""Pure-stdlib pgdorm ORM query, context-scope, and escape-hatch body extractor."""

import ast
from dataclasses import dataclass, field, replace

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
_CTE_WRAPPER_FUNCS: frozenset[str] = frozenset({"with_"})
_CTE_DEF_FUNCS: frozenset[str] = frozenset({"cte"})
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


@dataclass(frozen=True, kw_only=True, slots=True)
class _OrmWalkState:
    ctx: OrmBodyContext
    edges: list[ExtractedEdge] = field(default_factory=list)
    cte_var_edges: dict[str, list[int]] = field(default_factory=dict)
    exec_write_lines: set[int] = field(default_factory=set)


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
    state: _OrmWalkState,
    scope_ctx: str,
) -> None:
    ctx, edges = state.ctx, state.edges
    if method in EXEC_WRITE_METHODS:
        before = len(edges)
        handle_exec_write_method(call, method, ctx, scope_ctx, edges)
        if any(e.kind_id == EdgeKind.WRITES_TABLE for e in edges[before:]):
            state.exec_write_lines.add(call.lineno)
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
    state: _OrmWalkState,
    scope_ctx: str,
) -> None:
    ctx, edges = state.ctx, state.edges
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
        _handle_chain_method(call, call.func.attr, state, scope_ctx)
        return
    if isinstance(call.func, ast.Name) and call.keywords and is_known_table_ref(call.func.id, ctx):
        emit_table_kw_writes(
            call, resolve_target(call.func.id, ctx.aliases, ctx.local_keys), ctx, edges
        )


def _retag_cte_var_edges(call: ast.Call, cte_detail: str, state: _OrmWalkState) -> None:
    for arg in call.args:
        if isinstance(arg, ast.Name) and (idxs := state.cte_var_edges.get(arg.id)):
            for idx in idxs:
                edge = state.edges[idx]
                if edge.kind_id == EdgeKind.WRITES_TABLE and not edge.detail:
                    state.edges[idx] = replace(edge, detail=cte_detail)


def _walk_expr_calls(node: ast.AST, state: _OrmWalkState, scope_ctx: str) -> None:
    if isinstance(node, ast.Call):
        dotted = attr_dotted(node.func)
        if is_pgdorm_leaf(dotted, state.ctx.aliases, _CTE_WRAPPER_FUNCS) is not None:
            child_ctx = scope_ctx or f"cte:{node.lineno}"
            _retag_cte_var_edges(node, child_ctx, state)
            for child in ast.iter_child_nodes(node):
                _walk_expr_calls(child, state, child_ctx)
            return
        _inspect_call_node(node, state, scope_ctx)
    for child in ast.iter_child_nodes(node):
        _walk_expr_calls(child, state, scope_ctx)


def _assigned_cte_name(stmt: ast.Assign | ast.AnnAssign, aliases: dict[str, str]) -> str | None:
    val = stmt.value
    if not isinstance(val, ast.Call):
        return None
    if is_pgdorm_leaf(attr_dotted(val.func), aliases, _CTE_DEF_FUNCS) is None:
        return None
    target = (
        stmt.target
        if isinstance(stmt, ast.AnnAssign)
        else (stmt.targets[0] if len(stmt.targets) == 1 else None)
    )
    return target.id if isinstance(target, ast.Name) else None


def _walk_with_stmt(
    stmt: ast.With | ast.AsyncWith,
    state: _OrmWalkState,
    scope_ctx: str,
) -> None:
    ctx, edges = state.ctx, state.edges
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
        _walk_expr_calls(item.context_expr, state, scope_ctx)
    for inner in stmt.body:
        _walk_stmt_orm(inner, state, next_ctx)


def _walk_stmt_orm(stmt: ast.stmt, state: _OrmWalkState, scope_ctx: str) -> None:
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        _walk_with_stmt(stmt, state, scope_ctx)
        return
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    cte_name: str | None = None
    start_idx = len(state.edges)
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        record_assigned_table(stmt, state.ctx)
        cte_name = _assigned_cte_name(stmt, state.ctx.aliases)
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            _walk_stmt_orm(child, state, scope_ctx)
        else:
            _walk_expr_calls(child, state, scope_ctx)
    if cte_name is not None:
        state.cte_var_edges[cte_name] = list(range(start_idx, len(state.edges)))


def extract_body_orm_edges(
    body: list[ast.stmt],
    *,
    ctx: OrmBodyContext,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
) -> list[ExtractedEdge]:
    """Extract pgdorm read/write table & column edges, context scopes, and escape hatches."""
    state = _OrmWalkState(ctx=ctx)
    seed_param_var_tables(func_node, ctx)
    scope_ctx = _detect_param_context(func_node)
    if scope_ctx and func_node is not None:
        state.edges.append(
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
        _walk_stmt_orm(stmt, state, scope_ctx)
    if isinstance(func_node, ast.FunctionDef) and not state.exec_write_lines:
        state.edges[:] = [
            replace(e, detail="builder")
            if e.kind_id == EdgeKind.WRITES_TABLE and e.detail not in ("transaction", "pipeline")
            else e
            for e in state.edges
        ]
    return state.edges
