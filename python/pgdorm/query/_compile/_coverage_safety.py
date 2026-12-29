"""Static safety and probeability analysis over typed Python query & expression ASTs."""

from pgdorm.enums import RowLockWait
from pgdorm.model import (
    CurrvalNode,
    ExistsNode,
    ExprNode,
    FuncNode,
    InSubqueryNode,
    SubqueryNode,
    deceptive_stable_builtins,
    is_session_mutating_builtin,
    lookup_builtin_func,
)
from pgdorm.query._ast import (
    Cte,
    Executable,
    RecursiveCte,
    Select,
    WriteCte,
    iter_expr_nodes,
)

_EXTRA_SRF_NAMES: frozenset[str] = frozenset(
    {
        "generate_series",
        "generate_subscripts",
        "pg_stat_statements",
        "regexp_matches",
        "regexp_split_to_table",
        "string_to_table",
        "unnest",
    }
)


def _strip_pg_catalog(name: str) -> tuple[str, bool]:
    low = name.lower()
    if low.startswith("pg_catalog."):
        return low.split(".", 1)[1], True
    return low, "." not in low


_SAFE_NILADIC_KEYWORDS: frozenset[str] = frozenset(
    {
        "current_catalog",
        "current_date",
        "current_role",
        "current_schema",
        "current_time",
        "current_timestamp",
        "current_user",
        "localtime",
        "localtimestamp",
        "session_user",
        "user",
    }
)


def _check_func_node(node: FuncNode, safe_functions: frozenset[str]) -> str | None:
    bare, is_pg_or_bare = _strip_pg_catalog(node.name)
    full = node.name.lower()
    if node.niladic or bare in _SAFE_NILADIC_KEYWORDS:
        return None
    reason: str | None = None
    if bare in deceptive_stable_builtins() or is_session_mutating_builtin(bare):
        reason = f"volatile_function:{bare}"
    elif bare in _EXTRA_SRF_NAMES:
        reason = f"set_returning_expr:{bare}"
    else:
        builtin = lookup_builtin_func(bare) if is_pg_or_bare else None
        if builtin is not None:
            if builtin.kind == "set_returning":
                reason = f"set_returning_expr:{bare}"
        elif bare not in safe_functions and full not in safe_functions:
            reason = f"volatile_function:{bare}"
    return reason


def _check_expr_node(
    node: ExprNode, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if isinstance(node, CurrvalNode):
        return "volatile_function:currval"
    if (
        isinstance(node, FuncNode)
        and (reason := _check_func_node(node, safe_functions)) is not None
    ):
        return reason
    if isinstance(node, (SubqueryNode, ExistsNode, InSubqueryNode)):
        assert isinstance(node.payload, Executable)
        if (sub_reason := _check_stmt(node.payload, safe_functions, seen_ctes)) is not None:
            return sub_reason
    for child in node.children():
        if (reason := _check_expr_node(child, safe_functions, seen_ctes)) is not None:
            return reason
    return None


def _check_expr(obj: object, safe_functions: frozenset[str], seen_ctes: set[int]) -> str | None:
    for node in iter_expr_nodes(obj):
        if (reason := _check_expr_node(node, safe_functions, seen_ctes)) is not None:
            return reason
    return None


def _check_cte_source(
    src: object, safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    reason: str | None = None
    if isinstance(src, WriteCte):
        reason = "writable_cte"
    elif isinstance(src, Cte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        reason = _check_stmt(src.query, safe_functions, seen_ctes)
    elif isinstance(src, RecursiveCte) and id(src) not in seen_ctes:
        seen_ctes.add(id(src))
        reason = _check_stmt(src.base, safe_functions, seen_ctes) or _check_stmt(
            src.step, safe_functions, seen_ctes
        )
    return reason


def _check_stmt(
    stmt: Executable[object], safe_functions: frozenset[str], seen_ctes: set[int]
) -> str | None:
    if (
        isinstance(stmt, Select)
        and stmt.row_lock is not None
        and stmt.row_lock.wait is RowLockWait.SKIP_LOCKED
    ):
        return "skip_locked"
    ch = stmt.children()
    for src in ch.sources:
        if (reason := _check_cte_source(src, safe_functions, seen_ctes)) is not None:
            return reason
    for sub in ch.stmts:
        if (reason := _check_stmt(sub, safe_functions, seen_ctes)) is not None:
            return reason
    for expr in ch.exprs:
        if (reason := _check_expr(expr, safe_functions, seen_ctes)) is not None:
            return reason
    return None


def check_probe_safety(
    stmt: Executable[object] | None, *, safe_functions: frozenset[str] = frozenset()
) -> str | None:
    """Return a `ProbeSkipReason` string if `stmt` cannot be safely shadow-probed, else `None`."""
    if stmt is None:
        return "no_ast"
    return _check_stmt(stmt, safe_functions, set())


def has_unknown_functions(stmt: Executable[object] | None) -> bool:
    """Return True if `stmt` calls any function not in the built-in catalog."""
    reason = check_probe_safety(stmt, safe_functions=frozenset())
    return reason is not None and reason.startswith("volatile_function:")


__all__ = [
    "check_probe_safety",
    "has_unknown_functions",
]
