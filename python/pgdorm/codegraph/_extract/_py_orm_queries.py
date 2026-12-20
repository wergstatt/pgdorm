"""Pure-stdlib pgdorm ORM query, context-scope, and escape-hatch body extractor."""

import ast
from dataclasses import dataclass

from pgdorm.codegraph._extract._py_orm_enrich import (
    attr_dotted,
    is_pgdorm_leaf,
    kw_str,
    orm_edge,
    resolve_dotted,
    resolve_target,
)
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, NodeKind, ProvenanceKind

__all__ = ["OrmBodyContext", "extract_body_orm_edges"]

_READ_FUNCS: frozenset[str] = frozenset({"select", "select_expr"})
_WRITE_FUNCS: frozenset[str] = frozenset({"insert", "insert_many", "update", "delete", "merge"})
_READ_CHAIN_METHODS: frozenset[str] = frozenset({"join", "left_join", "from_"})
_READ_CLAUSE_METHODS: frozenset[str] = frozenset(
    {"columns", "where", "order_by", "group_by", "having", "returning", "on", "join", "left_join"}
)
_WRITE_COL_METHODS: frozenset[str] = frozenset({"set", "values", "on_conflict_do_update"})
_ON_CONFLICT_SKIP_KWS: frozenset[str] = frozenset({"by_name", "exclude", "where"})
_ESCAPE_HATCH_METHODS: frozenset[str] = frozenset({"allow_seq_scan", "allow_unprobeable"})
_ESCAPE_HATCH_FUNCS: frozenset[str] = frozenset({"run_external_sql_tx"})


@dataclass(frozen=True, kw_only=True, slots=True)
class OrmBodyContext:
    file_path: str
    scope_key: str
    aliases: dict[str, str]
    local_keys: dict[str, str]
    local_kinds: dict[str, int]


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


def _has_transaction_param(node: ast.FunctionDef | ast.AsyncFunctionDef | None) -> bool:
    if node is None:
        return False
    all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    for arg in all_args:
        if arg.annotation is not None and "Transaction" in ast.unparse(arg.annotation):
            return True
    return False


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


def _emit_table_kw_writes(
    call: ast.Call,
    tbl_key: str,
    ctx: OrmBodyContext,
    edges: list[ExtractedEdge],
    *,
    skip_kws: frozenset[str] = frozenset(),
) -> None:
    for kw in call.keywords:
        if kw.arg is None or kw.arg in skip_kws:
            continue
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                f"{tbl_key}.{kw.arg}",
                EdgeKind.WRITES_COLUMN,
                call.lineno,
                confidence=85,
            )
        )


def _emit_read_columns(expr: ast.AST, ctx: OrmBodyContext, edges: list[ExtractedEdge]) -> None:
    for sub in ast.walk(expr):
        if not isinstance(sub, ast.Attribute):
            continue
        if sub.attr.startswith("_") or not isinstance(sub.value, ast.Name):
            continue
        owner = sub.value.id
        if not owner or not owner[0].isupper():
            continue
        if owner not in ctx.local_keys and owner not in ctx.aliases:
            continue
        if owner in ctx.local_kinds and ctx.local_kinds[owner] != NodeKind.PG_TABLE:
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
            _emit_table_kw_writes(arg, tbl_key, ctx, edges)
        return
    if (dotted := attr_dotted(arg)) is None:
        return
    if "." in dotted:
        owner, col = dotted.rsplit(".", maxsplit=1)
        if owner and owner[0].isupper() and not col.startswith("_"):
            tbl_key = resolve_target(owner, ctx.aliases, ctx.local_keys)
            edges.append(
                orm_edge(
                    ctx.file_path,
                    ctx.scope_key,
                    f"{tbl_key}.{col}",
                    EdgeKind.READS_COLUMN,
                    line,
                    confidence=85,
                )
            )
            return
    tbl_key = resolve_target(dotted, ctx.aliases, ctx.local_keys)
    edges.append(orm_edge(ctx.file_path, ctx.scope_key, tbl_key, edge_kind, line, detail=detail))


def _emit_insert_many_col_writes(
    call: ast.Call, ctx: OrmBodyContext, edges: list[ExtractedEdge]
) -> None:
    if len(call.args) < 2:
        return
    tbl_dot = attr_dotted(call.args[0])
    if tbl_dot is None:
        return
    tbl_key = resolve_target(tbl_dot, ctx.aliases, ctx.local_keys)
    for sub in ast.walk(call.args[1]):
        if isinstance(sub, ast.Call) and attr_dotted(sub.func) == tbl_dot:
            _emit_table_kw_writes(sub, tbl_key, ctx, edges)


def _handle_query_func_call(
    call: ast.Call,
    leaf: str,
    ctx: OrmBodyContext,
    in_tx: bool,
    edges: list[ExtractedEdge],
) -> None:
    is_write = leaf in _WRITE_FUNCS
    edge_kind = EdgeKind.WRITES_TABLE if is_write else EdgeKind.READS_TABLE
    detail = "transaction" if (is_write and in_tx) else ""
    target_args = call.args[:1] if leaf == "insert_many" else call.args
    for arg in target_args:
        _handle_query_arg(arg, leaf, edge_kind, detail, call.lineno, ctx, edges)
    if leaf == "insert_many":
        _emit_insert_many_col_writes(call, ctx, edges)
    if leaf in _READ_FUNCS:
        for arg in call.args:
            _emit_read_columns(arg, ctx, edges)


def _emit_chain_table_read(call: ast.Call, ctx: OrmBodyContext, edges: list[ExtractedEdge]) -> None:
    if not call.args or (dotted := attr_dotted(call.args[0])) is None:
        return
    owner = dotted.split(".", maxsplit=1)[0]
    if owner and owner[0].isupper() and (owner in ctx.local_keys or owner in ctx.aliases):
        tbl_key = resolve_target(dotted, ctx.aliases, ctx.local_keys)
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                tbl_key,
                EdgeKind.READS_TABLE,
                call.lineno,
                confidence=85,
            )
        )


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
            ctx.file_path,
            ctx.scope_key,
            f"hatch:{method}",
            EdgeKind.USES_ESCAPE_HATCH,
            call.lineno,
            detail=reason or method,
        )
    )


def _handle_chain_method(
    call: ast.Call,
    method: str,
    ctx: OrmBodyContext,
    edges: list[ExtractedEdge],
) -> None:
    if method in _READ_CHAIN_METHODS:
        _emit_chain_table_read(call, ctx, edges)
    if method in _READ_CLAUSE_METHODS:
        for arg in call.args:
            _emit_read_columns(arg, ctx, edges)
        for kw in call.keywords:
            _emit_read_columns(kw.value, ctx, edges)
    if method in _WRITE_COL_METHODS and (tbl_key := _root_query_table(call, ctx)) is not None:
        skip = _ON_CONFLICT_SKIP_KWS if method == "on_conflict_do_update" else frozenset()
        _emit_table_kw_writes(call, tbl_key, ctx, edges, skip_kws=skip)
    if method in _ESCAPE_HATCH_METHODS:
        _emit_escape_hatch_method(call, method, ctx, edges)


def _inspect_call_node(
    call: ast.Call,
    ctx: OrmBodyContext,
    in_tx: bool,
    edges: list[ExtractedEdge],
) -> None:
    dotted = attr_dotted(call.func)
    if (leaf := is_pgdorm_leaf(dotted, ctx.aliases, _READ_FUNCS | _WRITE_FUNCS)) is not None:
        _handle_query_func_call(call, leaf, ctx, in_tx, edges)
        return
    if is_pgdorm_leaf(dotted, ctx.aliases, _ESCAPE_HATCH_FUNCS) is not None or (
        dotted is not None and dotted.rsplit(".", maxsplit=1)[-1] in _ESCAPE_HATCH_FUNCS
    ):
        reason = kw_str(call, "reason") or "run_external_sql_tx"
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                "hatch:run_external_sql_tx",
                EdgeKind.USES_ESCAPE_HATCH,
                call.lineno,
                detail=reason,
            )
        )
        return
    if isinstance(call.func, ast.Attribute):
        _handle_chain_method(call, call.func.attr, ctx, edges)
        return
    if isinstance(call.func, ast.Name) and call.keywords:
        name = call.func.id
        if ctx.local_kinds.get(name) == NodeKind.PG_TABLE:
            _emit_table_kw_writes(call, ctx.local_keys[name], ctx, edges)
        elif name in ctx.aliases and name[0].isupper():
            _emit_table_kw_writes(
                call, resolve_target(name, ctx.aliases, ctx.local_keys), ctx, edges
            )


def _walk_expr_calls(
    node: ast.AST, ctx: OrmBodyContext, in_tx: bool, edges: list[ExtractedEdge]
) -> None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            _inspect_call_node(sub, ctx, in_tx, edges)


def _walk_with_stmt(
    stmt: ast.With | ast.AsyncWith,
    ctx: OrmBodyContext,
    in_tx: bool,
    edges: list[ExtractedEdge],
) -> None:
    next_tx = in_tx
    for item in stmt.items:
        if (ctx_kind := _detect_with_context_kind(item, ctx.aliases)) is not None:
            edges.append(
                orm_edge(
                    ctx.file_path,
                    ctx.scope_key,
                    f"ctx:{ctx_kind}",
                    EdgeKind.WITHIN_CONTEXT,
                    stmt.lineno,
                    detail=ctx_kind,
                )
            )
            if ctx_kind == "transaction":
                next_tx = True
        _walk_expr_calls(item.context_expr, ctx, in_tx, edges)
    for inner in stmt.body:
        _walk_stmt_orm(inner, ctx, next_tx, edges)


def _walk_stmt_orm(
    stmt: ast.stmt,
    ctx: OrmBodyContext,
    in_tx: bool,
    edges: list[ExtractedEdge],
) -> None:
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        _walk_with_stmt(stmt, ctx, in_tx, edges)
        return
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            _walk_stmt_orm(child, ctx, in_tx, edges)
        else:
            _walk_expr_calls(child, ctx, in_tx, edges)


def extract_body_orm_edges(
    body: list[ast.stmt],
    *,
    ctx: OrmBodyContext,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
) -> list[ExtractedEdge]:
    """Extract pgdorm read/write table & column edges, context scopes, and escape hatches."""
    edges: list[ExtractedEdge] = []
    in_tx = _has_transaction_param(func_node)
    if in_tx and func_node is not None:
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.scope_key,
                "ctx:transaction",
                EdgeKind.WITHIN_CONTEXT,
                func_node.lineno,
                provenance_id=ProvenanceKind.TYPE_RESOLVED,
                confidence=85,
                detail="transaction",
            )
        )
    for stmt in body:
        _walk_stmt_orm(stmt, ctx, in_tx, edges)
    return edges
