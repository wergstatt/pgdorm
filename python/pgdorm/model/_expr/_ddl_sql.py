"""Deterministic precedence-aware DDL & RLS policy SQL emitter over `ExprNode` AST."""

from collections.abc import Callable, Iterable
from typing import Protocol, runtime_checkable

from pgdorm.model._expr._ast import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExcludedNode,
    ExistsNode,
    ExprNode,
    ExtractNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    OldNewNode,
    ParamNode,
    PolicySubqueryCheck,
    SubqueryNode,
    TableRowNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)
from pgdorm.model._expr._ddl_lit import emit_lit_ddl
from pgdorm.model._expr._idents import maybe_quote_ident
from pgdorm.model._expr._pg_type import PgType

_BIN_PREC: dict[str, int] = {
    "||": 35,
    "+": 40,
    "-": 40,
    "*": 50,
    "/": 50,
    "%": 50,
    "->": 60,
    "->>": 60,
}

_FORBIDDEN_NODE_MSG: dict[type[ExprNode], str] = {
    ParamNode: "DDL/policy expressions cannot contain parameter slots ($N)",
    ExcludedNode: "DDL/policy expressions cannot reference EXCLUDED columns",
    WindowNode: "DDL/policy expressions cannot contain window and aggregate clauses",
    FilterNode: "DDL/policy expressions cannot contain window and aggregate clauses",
    OldNewNode: "DDL/policy expressions cannot reference OLD/NEW rows",
    CurrvalNode: "DDL/policy expressions cannot call currval()",
}


def _emit_unary(node: UnaryOpNode, *, policy: bool, parent_prec: int) -> str:
    if node.op == "NOT":
        inner = _emit_node(node.operand, policy=policy, parent_prec=22)
        s = f"NOT ({inner})" if not inner.startswith("(") else f"NOT {inner}"
        return f"({s})" if parent_prec > 22 else s
    inner = _emit_node(node.operand, policy=policy, parent_prec=55)
    if isinstance(node.operand, UnaryOpNode) and node.operand.op == "-":
        inner = f"({inner})"
    s = f"-{inner}"
    return f"({s})" if parent_prec > 55 else s


def _emit_binary(node: BinaryOpNode, *, policy: bool, parent_prec: int) -> str:
    prec = _BIN_PREC.get(node.op, 30)
    lhs = _emit_node(node.left, policy=policy, parent_prec=prec)
    rhs = _emit_node(node.right, policy=policy, parent_prec=prec + 1)
    s = f"{lhs} {node.op} {rhs}"
    return f"({s})" if parent_prec > prec else s


def _emit_bool_combine(node: BoolCombineNode, *, policy: bool, parent_prec: int) -> str:
    prec = 20 if node.op == "AND" else 10
    parts: list[str] = []
    for item in node.items:
        part = _emit_node(item, policy=policy, parent_prec=prec)
        needs_wrap = not isinstance(item, (ColNode, LitNode, FuncNode, ExistsNode, InSubqueryNode))
        if needs_wrap and not (part.startswith("(") and part.endswith(")")):
            part = f"({part})"
        parts.append(part)
    s = f" {node.op} ".join(parts)
    return f"({s})" if parent_prec > prec else s


def _emit_compare(node: CompareNode, *, policy: bool, parent_prec: int) -> str:
    lhs = _emit_node(node.left, policy=policy, parent_prec=30)
    rhs = _emit_node(node.right, policy=policy, parent_prec=30)
    s = f"{lhs} {node.op} {rhs}"
    return f"({s})" if parent_prec > 25 else s


def _emit_in_any(node: InAnyNode, *, policy: bool, parent_prec: int) -> str:
    op = "<> ALL" if node.negated else "= ANY"
    lhs = _emit_node(node.left, policy=policy, parent_prec=30)
    rhs = _emit_node(node.right, policy=policy)
    s = f"{lhs} {op} ({rhs})"
    return f"({s})" if parent_prec > 25 else s


def _emit_between(node: BetweenNode, *, policy: bool, parent_prec: int) -> str:
    kw = "NOT BETWEEN" if node.negated else "BETWEEN"
    ex = _emit_node(node.expr, policy=policy, parent_prec=30)
    lo = _emit_node(node.low, policy=policy, parent_prec=30)
    hi = _emit_node(node.high, policy=policy, parent_prec=30)
    s = f"{ex} {kw} {lo} AND {hi}"
    return f"({s})" if parent_prec > 25 else s


def _emit_like(node: LikeNode, *, policy: bool, parent_prec: int) -> str:
    kw = ("NOT " if node.negated else "") + ("ILIKE" if node.ilike else "LIKE")
    ex = _emit_node(node.expr, policy=policy, parent_prec=30)
    pat = _emit_node(node.pattern, policy=policy, parent_prec=30)
    s = f"{ex} {kw} {pat}"
    if node.escape is not None:
        s += f" ESCAPE {_emit_node(node.escape, policy=policy)}"
    return f"({s})" if parent_prec > 25 else s


def _emit_is_null(node: IsNullNode, *, policy: bool, parent_prec: int) -> str:
    kw = "IS NOT NULL" if node.negated else "IS NULL"
    s = f"{_emit_node(node.expr, policy=policy, parent_prec=30)} {kw}"
    return f"({s})" if parent_prec > 25 else s


def _emit_is_bool(node: IsBoolNode, *, policy: bool, parent_prec: int) -> str:
    val_s = "TRUE" if node.value else "FALSE"
    kw = f"IS NOT {val_s}" if node.negated else f"IS {val_s}"
    s = f"{_emit_node(node.expr, policy=policy, parent_prec=30)} {kw}"
    return f"({s})" if parent_prec > 25 else s


def _emit_is_distinct(node: IsDistinctNode, *, policy: bool, parent_prec: int) -> str:
    kw = "IS NOT DISTINCT FROM" if node.negated else "IS DISTINCT FROM"
    lhs = _emit_node(node.left, policy=policy, parent_prec=30)
    rhs = _emit_node(node.right, policy=policy, parent_prec=30)
    s = f"{lhs} {kw} {rhs}"
    return f"({s})" if parent_prec > 25 else s


def _emit_func(node: FuncNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    if node.is_aggregate or node.is_window:
        raise ValueError("DDL/policy expressions cannot contain window and aggregate clauses")
    if node.niladic:
        return node.name
    args_sql = ", ".join(_emit_node(a, policy=policy) for a in node.args)
    return f"{node.name}({args_sql})"


def _emit_cast(node: CastNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    return f"cast({_emit_node(node.expr, policy=policy)} AS {PgType.parse(node.pg_type).sql})"


def _emit_extract(node: ExtractNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    return f"extract({node.field.value} FROM {_emit_node(node.expr, policy=policy)})"


def _emit_case(node: CaseNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    arms = " ".join(
        f"WHEN {_emit_node(c, policy=policy)} THEN {_emit_node(v, policy=policy)}"
        for c, v in node.whens
    )
    else_s = f" ELSE {_emit_node(node.else_expr, policy=policy)}" if node.else_expr else ""
    return f"CASE {arms}{else_s} END"


def _emit_tuple(node: TupleNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    return "(" + ", ".join(_emit_node(i, policy=policy) for i in node.items) + ")"


def _emit_collate(node: CollateNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    return f"{_emit_node(node.expr, policy=policy, parent_prec=60)} COLLATE {node.collation}"


def _emit_at_tz(node: AtTimeZoneNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    ex = _emit_node(node.expr, policy=policy, parent_prec=60)
    return f"{ex} AT TIME ZONE {_emit_node(node.tz, policy=policy)}"


_POLICY_SUBQUERY_COMPILER: (
    Callable[[object], tuple[str, tuple[PolicySubqueryCheck, ...]]] | None
) = None


def register_policy_subquery_compiler(
    compiler: Callable[[object], tuple[str, tuple[PolicySubqueryCheck, ...]]],
) -> None:
    """Register the `query` layer callback that compiles `Select` subqueries inside RLS policies."""
    global _POLICY_SUBQUERY_COMPILER  # noqa: PLW0603
    _POLICY_SUBQUERY_COMPILER = compiler


@runtime_checkable
class _PolicySqlCompilable(Protocol):
    def _compile_policy_sql(self) -> tuple[str, Iterable[PolicySubqueryCheck]]: ...


def _compile_subquery_for_policy(payload: object) -> tuple[str, tuple[PolicySubqueryCheck, ...]]:
    if isinstance(payload, _PolicySqlCompilable):
        sql, checks = payload._compile_policy_sql()
        return str(sql), tuple(checks)
    if _POLICY_SUBQUERY_COMPILER is not None:
        return _POLICY_SUBQUERY_COMPILER(payload)
    raise ValueError("Policy subquery is missing compiled policy SQL")


def _emit_exists(node: ExistsNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    if not policy:
        raise ValueError("subqueries are not valid in DDL expressions")
    sql = (
        node.policy_sql
        if node.policy_sql is not None
        else _compile_subquery_for_policy(node.payload)[0]
    )
    prefix = "NOT EXISTS" if node.negated else "EXISTS"
    return f"{prefix} ({sql})"


def _emit_in_subquery(node: InSubqueryNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    if not policy:
        raise ValueError("subqueries are not valid in DDL expressions")
    sql = (
        node.policy_sql
        if node.policy_sql is not None
        else _compile_subquery_for_policy(node.payload)[0]
    )
    kw = "NOT IN" if node.negated else "IN"
    return f"{_emit_node(node.left, policy=policy, parent_prec=30)} {kw} ({sql})"


def _emit_subquery(node: SubqueryNode, *, policy: bool, parent_prec: int) -> str:
    _ = parent_prec
    if not policy:
        raise ValueError("subqueries are not valid in DDL expressions")
    sql = (
        node.policy_sql
        if node.policy_sql is not None
        else _compile_subquery_for_policy(node.payload)[0]
    )
    return f"({sql})"


def _emit_col(node: ColNode, *, policy: bool, parent_prec: int) -> str:
    _ = (policy, parent_prec)
    return maybe_quote_ident(node.name)


def _emit_lit(node: LitNode, *, policy: bool, parent_prec: int) -> str:
    _ = (policy, parent_prec)
    return emit_lit_ddl(node)


def _emit_table_row(node: TableRowNode, *, policy: bool, parent_prec: int) -> str:
    _ = (policy, parent_prec)
    return maybe_quote_ident(node.table)


_EMITTERS: dict[type[ExprNode], Callable[..., str]] = {
    ColNode: _emit_col,
    LitNode: _emit_lit,
    TableRowNode: _emit_table_row,
    UnaryOpNode: _emit_unary,
    BinaryOpNode: _emit_binary,
    BoolCombineNode: _emit_bool_combine,
    CompareNode: _emit_compare,
    InAnyNode: _emit_in_any,
    BetweenNode: _emit_between,
    LikeNode: _emit_like,
    IsNullNode: _emit_is_null,
    IsBoolNode: _emit_is_bool,
    IsDistinctNode: _emit_is_distinct,
    FuncNode: _emit_func,
    CastNode: _emit_cast,
    ExtractNode: _emit_extract,
    CaseNode: _emit_case,
    TupleNode: _emit_tuple,
    CollateNode: _emit_collate,
    AtTimeZoneNode: _emit_at_tz,
    ExistsNode: _emit_exists,
    InSubqueryNode: _emit_in_subquery,
    SubqueryNode: _emit_subquery,
}


def _emit_node(node: ExprNode, *, policy: bool, parent_prec: int = 0) -> str:
    nt = type(node)
    if nt is ParamNode and policy:
        raise ValueError("parameter slots ($N) are not valid in RLS policy expressions")
    if nt in _FORBIDDEN_NODE_MSG:
        raise ValueError(_FORBIDDEN_NODE_MSG[nt])
    emitter = _EMITTERS.get(nt)
    if emitter is None:
        raise ValueError(f"Unsupported expression node in DDL/policy SQL: {nt.__name__}")
    return emitter(node, policy=policy, parent_prec=parent_prec)


def to_ddl_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic unqualified PostgreSQL DDL SQL."""
    return _emit_node(node, policy=False)


def to_policy_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic PostgreSQL RLS policy SQL."""
    return _emit_node(node, policy=True)


def _children_of(node: ExprNode) -> tuple[ExprNode, ...]:
    out: tuple[ExprNode, ...] | None = None
    if isinstance(node, UnaryOpNode):
        out = (node.operand,)
    elif isinstance(node, (CastNode, ExtractNode, CollateNode, IsNullNode, IsBoolNode)):
        out = (node.expr,)
    elif isinstance(node, (BinaryOpNode, CompareNode, InAnyNode, IsDistinctNode)):
        out = (node.left, node.right)
    elif isinstance(node, BoolCombineNode):
        out = node.items
    elif isinstance(node, BetweenNode):
        out = (node.expr, node.low, node.high)
    elif isinstance(node, LikeNode):
        out = (node.expr, node.pattern, node.escape) if node.escape else (node.expr, node.pattern)
    return out if out is not None else _children_of_extended(node)


def _children_of_extended(node: ExprNode) -> tuple[ExprNode, ...]:
    out: tuple[ExprNode, ...] = ()
    if isinstance(node, FuncNode):
        out = node.args
    elif isinstance(node, FilterNode):
        out = (node.agg, node.predicate)
    elif isinstance(node, WindowNode):
        out = (node.expr, *node.partition_by)
    elif isinstance(node, CaseNode):
        out = _case_children(node)
    elif isinstance(node, TupleNode):
        out = node.items
    elif isinstance(node, AtTimeZoneNode):
        out = (node.expr, node.tz)
    elif isinstance(node, InSubqueryNode):
        out = (node.left,)
    return out


def _case_children(n: CaseNode) -> tuple[ExprNode, ...]:
    flat = [x for pair in n.whens for x in pair]
    if n.else_expr is not None:
        flat.append(n.else_expr)
    return tuple(flat)


def _walk_nodes(node: ExprNode) -> list[ExprNode]:
    out: list[ExprNode] = []
    stack: list[ExprNode] = [node]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(_children_of(cur))
    return out


def policy_subqueries(node: ExprNode) -> tuple[PolicySubqueryCheck, ...]:
    checks: list[PolicySubqueryCheck] = []
    for sub in _walk_nodes(node):
        if isinstance(sub, (ExistsNode, InSubqueryNode, SubqueryNode)):
            if sub.policy_checks:
                checks.extend(sub.policy_checks)
            elif sub.payload is not None:
                checks.extend(_compile_subquery_for_policy(sub.payload)[1])
    return tuple(checks)


def collect_subquery_nodes(
    node: ExprNode,
) -> tuple[ExistsNode | InSubqueryNode | SubqueryNode, ...]:
    return tuple(
        sub
        for sub in _walk_nodes(node)
        if isinstance(sub, (ExistsNode, InSubqueryNode, SubqueryNode))
    )


def contains_aggregate(node: ExprNode) -> bool:
    return any(
        (isinstance(n, FuncNode) and n.is_aggregate) or isinstance(n, FilterNode)
        for n in _walk_nodes(node)
    )


def contains_window(node: ExprNode) -> bool:
    return any(
        isinstance(n, WindowNode) or (isinstance(n, FuncNode) and n.is_window)
        for n in _walk_nodes(node)
    )


def referenced_col_names(node: ExprNode) -> frozenset[str]:
    return frozenset(n.name for n in _walk_nodes(node) if isinstance(n, ColNode))


__all__ = [
    "collect_subquery_nodes",
    "contains_aggregate",
    "contains_window",
    "policy_subqueries",
    "referenced_col_names",
    "register_policy_subquery_compiler",
    "to_ddl_sql",
    "to_policy_sql",
]
