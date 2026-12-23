"""Executor-method read/write extraction and local table-type tracking for pgdorm ORM bodies."""

import ast
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._py_orm_enrich import (
    attr_dotted,
    is_pascal_name,
    orm_edge,
    resolve_target,
)
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, NodeKind

__all__ = [
    "EXEC_READ_METHODS",
    "EXEC_WRITE_METHODS",
    "OrmBodyContext",
    "emit_insert_many_col_writes",
    "emit_table_kw_writes",
    "handle_exec_read_method",
    "handle_exec_write_method",
    "is_known_table_ref",
    "record_assigned_table",
    "seed_param_var_tables",
]

EXEC_WRITE_METHODS: frozenset[str] = frozenset(
    {"insert", "insert_many", "update", "update_versioned", "delete", "delete_versioned", "stage"}
)
EXEC_READ_METHODS: frozenset[str] = frozenset({"get", "exists"})
_TABLE_WRAPPERS: frozenset[str] = frozenset(
    {"Create", "Patch", "Sequence", "list", "tuple", "Iterable"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class OrmBodyContext:
    file_path: str
    scope_key: str
    aliases: dict[str, str]
    local_keys: dict[str, str]
    local_kinds: dict[str, int]
    var_tables: dict[str, str] = field(default_factory=dict)


def is_known_table_ref(dotted: str, ctx: OrmBodyContext) -> bool:
    if (kind := ctx.local_kinds.get(dotted)) is not None:
        return kind == NodeKind.PG_TABLE
    head = dotted.split(".", maxsplit=1)[0]
    leaf = dotted.rsplit(".", maxsplit=1)[-1]
    if not is_pascal_name(leaf):
        return False
    return head in ctx.local_keys or head in ctx.aliases


def _table_from_annotation(ann: ast.expr | None, ctx: OrmBodyContext) -> str | None:
    if ann is None:
        return None
    cur = ann
    if isinstance(cur, ast.Subscript):
        head = attr_dotted(cur.value)
        leaf = head.rsplit(".", maxsplit=1)[-1] if head else ""
        if leaf in _TABLE_WRAPPERS:
            cur = cur.slice
    dotted = attr_dotted(cur)
    if dotted is not None and is_known_table_ref(dotted, ctx):
        return resolve_target(dotted, ctx.aliases, ctx.local_keys)
    return None


def seed_param_var_tables(
    node: ast.FunctionDef | ast.AsyncFunctionDef | None, ctx: OrmBodyContext
) -> None:
    if node is None:
        return
    for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
        if (tbl_key := _table_from_annotation(arg.annotation, ctx)) is not None:
            ctx.var_tables[arg.arg] = tbl_key


def _resolve_table_arg(arg: ast.expr, ctx: OrmBodyContext) -> tuple[str | None, ast.Call | None]:
    if isinstance(arg, ast.Call):
        dotted = attr_dotted(arg.func)
        if dotted is not None:
            owner = dotted.removesuffix(".patch") if dotted.endswith(".patch") else dotted
            if is_known_table_ref(owner, ctx):
                return resolve_target(owner, ctx.aliases, ctx.local_keys), arg
        return None, None
    if isinstance(arg, ast.Name) and arg.id in ctx.var_tables:
        return ctx.var_tables[arg.id], None
    if (dotted := attr_dotted(arg)) is not None and is_known_table_ref(dotted, ctx):
        return resolve_target(dotted, ctx.aliases, ctx.local_keys), None
    return None, None


def record_assigned_table(stmt: ast.Assign | ast.AnnAssign, ctx: OrmBodyContext) -> None:
    if isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            tbl = _table_from_annotation(stmt.annotation, ctx)
            if tbl is None and stmt.value is not None:
                tbl, _ = _resolve_table_arg(stmt.value, ctx)
            if tbl is not None:
                ctx.var_tables[stmt.target.id] = tbl
        return
    if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        tbl, _ = _resolve_table_arg(stmt.value, ctx)
        if tbl is not None:
            ctx.var_tables[stmt.targets[0].id] = tbl


def emit_table_kw_writes(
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


def emit_insert_many_col_writes(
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
            emit_table_kw_writes(sub, tbl_key, ctx, edges)


def handle_exec_read_method(
    call: ast.Call, ctx: OrmBodyContext, edges: list[ExtractedEdge]
) -> None:
    if not call.args or (dotted := attr_dotted(call.args[0])) is None:
        return
    if "." in dotted:
        owner, col = dotted.rsplit(".", maxsplit=1)
        if is_known_table_ref(owner, ctx) and not col.startswith("_") and not col.isupper():
            tbl_key = resolve_target(owner, ctx.aliases, ctx.local_keys)
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.READS_TABLE, call.lineno,
                    confidence=85,
                )
            )  # fmt: skip
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, f"{tbl_key}.{col}", EdgeKind.READS_COLUMN,
                    call.lineno, confidence=85,
                )
            )  # fmt: skip
            return
    if is_known_table_ref(dotted, ctx):
        tbl_key = resolve_target(dotted, ctx.aliases, ctx.local_keys)
        edges.append(
            orm_edge(
                ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.READS_TABLE, call.lineno,
                confidence=85,
            )
        )  # fmt: skip


def _handle_exec_insert_many(
    call: ast.Call, ctx: OrmBodyContext, scope_ctx: str, edges: list[ExtractedEdge]
) -> None:
    tbl_key, _ = _resolve_table_arg(call.args[0], ctx)
    if tbl_key is not None:
        edges.append(
            orm_edge(
                ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.WRITES_TABLE, call.lineno,
                detail=scope_ctx,
            )
        )  # fmt: skip
        emit_insert_many_col_writes(call, ctx, edges)
        return
    seen_tbls: set[str] = set()
    for sub in ast.walk(call.args[0]):
        if not isinstance(sub, ast.Call):
            continue
        ctor = attr_dotted(sub.func)
        if ctor is None or not is_known_table_ref(ctor, ctx):
            continue
        tkey = resolve_target(ctor, ctx.aliases, ctx.local_keys)
        if tkey not in seen_tbls:
            seen_tbls.add(tkey)
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, tkey, EdgeKind.WRITES_TABLE, call.lineno,
                    detail=scope_ctx,
                )
            )  # fmt: skip
        emit_table_kw_writes(sub, tkey, ctx, edges)


def _table_from_col_expr(expr: ast.expr, ctx: OrmBodyContext) -> tuple[str, str] | None:
    dotted = attr_dotted(expr)
    if dotted is None or "." not in dotted:
        return None
    owner, col = dotted.rsplit(".", maxsplit=1)
    if is_known_table_ref(owner, ctx) and not col.startswith("_") and not col.isupper():
        return resolve_target(owner, ctx.aliases, ctx.local_keys), col
    return None


def _handle_exec_update_or_delete(
    call: ast.Call, method: str, ctx: OrmBodyContext, scope_ctx: str, edges: list[ExtractedEdge]
) -> None:
    tbl_key, ctor = _resolve_table_arg(call.args[0], ctx)
    if tbl_key is None and method != "delete" and len(call.args) >= 2:
        tbl_key, ctor = _resolve_table_arg(call.args[1], ctx)
    col_ref = _table_from_col_expr(call.args[0], ctx) if method == "delete" else None
    for kw in call.keywords:
        if kw.arg == "by" and (by_ref := _table_from_col_expr(kw.value, ctx)) is not None:
            col_ref = by_ref
    if col_ref is not None:
        col_tbl, col_name = col_ref
        tbl_key = tbl_key or col_tbl
        edges.append(
            orm_edge(
                ctx.file_path, ctx.scope_key, f"{col_tbl}.{col_name}", EdgeKind.READS_COLUMN,
                call.lineno, confidence=85,
            )
        )  # fmt: skip
    if tbl_key is None:
        return
    edges.append(
        orm_edge(
            ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.WRITES_TABLE, call.lineno,
            detail=scope_ctx,
        )
    )  # fmt: skip
    if ctor is not None:
        emit_table_kw_writes(ctor, tbl_key, ctx, edges)


def handle_exec_write_method(
    call: ast.Call, method: str, ctx: OrmBodyContext, scope_ctx: str, edges: list[ExtractedEdge]
) -> None:
    if not call.args:
        return
    if method in ("insert_many", "stage"):
        _handle_exec_insert_many(call, ctx, scope_ctx, edges)
        return
    if method == "insert":
        if len(call.args) != 1:
            return
        tbl_key, ctor = _resolve_table_arg(call.args[0], ctx)
        if tbl_key is not None:
            edges.append(
                orm_edge(
                    ctx.file_path, ctx.scope_key, tbl_key, EdgeKind.WRITES_TABLE, call.lineno,
                    detail=scope_ctx,
                )
            )  # fmt: skip
            if ctor is not None:
                emit_table_kw_writes(ctor, tbl_key, ctx, edges)
        return
    _handle_exec_update_or_delete(call, method, ctx, scope_ctx, edges)
