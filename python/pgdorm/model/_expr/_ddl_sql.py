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
    SubscriptNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)
from pgdorm.model._expr._ddl_lit import emit_lit_ddl
from pgdorm.model._expr._idents import maybe_quote_ident, quote_ident
from pgdorm.model._expr._op_specs import ASSOC_BINOPS, BINOP_PREC, Prec
from pgdorm.model._expr._pg_values import PgType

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
        inner = _emit_node(node.operand, policy=policy, parent_prec=Prec.NOT)
        s = f"NOT ({inner})" if not inner.startswith("(") else f"NOT {inner}"
        return f"({s})" if parent_prec > Prec.NOT else s
    inner = _emit_node(node.operand, policy=policy, parent_prec=Prec.COLLATE)
    if inner.startswith("-"):
        inner = f"({inner})"
    s = f"-{inner}"
    return f"({s})" if parent_prec > Prec.COLLATE else s


def _emit_binary(node: BinaryOpNode, *, policy: bool, parent_prec: int) -> str:
    prec = BINOP_PREC.get(node.op, Prec.OTHER)
    left_prec = (
        prec + 1
        if isinstance(node.left, BinaryOpNode)
        and BINOP_PREC.get(node.left.op, Prec.OTHER) == prec
        and (node.left.op != node.op or node.op not in ASSOC_BINOPS)
        else prec
    )
    lhs = _emit_node(node.left, policy=policy, parent_prec=left_prec)
    rhs = _emit_node(node.right, policy=policy, parent_prec=prec + 1)
    s = f"{lhs} {node.op} {rhs}"
    return f"({s})" if parent_prec > prec else s


def _emit_bool_combine(node: BoolCombineNode, *, policy: bool, parent_prec: int) -> str:
    prec = Prec.AND if node.op == "AND" else Prec.OR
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
    lhs = _emit_node(node.left, policy=policy, parent_prec=Prec.COMPARE + 1)
    rhs = _emit_node(node.right, policy=policy, parent_prec=Prec.COMPARE + 1)
    s = f"{lhs} {node.op} {rhs}"
    return f"({s})" if parent_prec > Prec.COMPARE else s


def _emit_in_any(node: InAnyNode, *, policy: bool, parent_prec: int) -> str:
    op = "<> ALL" if node.negated else "= ANY"
    lhs = _emit_node(node.left, policy=policy, parent_prec=Prec.COMPARE + 1)
    rhs = _emit_node(node.right, policy=policy)
    s = f"{lhs} {op} ({rhs})"
    return f"({s})" if parent_prec > Prec.COMPARE else s


def _emit_between(node: BetweenNode, *, policy: bool, parent_prec: int) -> str:
    kw = "NOT BETWEEN" if node.negated else "BETWEEN"
    ex = _emit_node(node.expr, policy=policy, parent_prec=Prec.COMPARE)
    lo = _emit_node(node.low, policy=policy, parent_prec=Prec.COMPARE)
    hi = _emit_node(node.high, policy=policy, parent_prec=Prec.COMPARE)
    s = f"{ex} {kw} {lo} AND {hi}"
    return f"({s})" if parent_prec > Prec.BETWEEN_LIKE else s


def _emit_like(node: LikeNode, *, policy: bool, parent_prec: int) -> str:
    kw = ("NOT " if node.negated else "") + ("ILIKE" if node.ilike else "LIKE")
    ex = _emit_node(node.expr, policy=policy, parent_prec=Prec.COMPARE)
    pat = _emit_node(node.pattern, policy=policy, parent_prec=Prec.COMPARE)
    s = f"{ex} {kw} {pat}"
    if node.escape is not None:
        s += f" ESCAPE {_emit_node(node.escape, policy=policy)}"
    return f"({s})" if parent_prec > Prec.BETWEEN_LIKE else s


def _emit_is_null(node: IsNullNode, *, policy: bool, parent_prec: int) -> str:
    kw = "IS NOT NULL" if node.negated else "IS NULL"
    s = f"{_emit_node(node.expr, policy=policy, parent_prec=Prec.IS + 1)} {kw}"
    return f"({s})" if parent_prec > Prec.IS else s


def _emit_is_bool(node: IsBoolNode, *, policy: bool, parent_prec: int) -> str:
    val_s = "TRUE" if node.value else "FALSE"
    kw = f"IS NOT {val_s}" if node.negated else f"IS {val_s}"
    s = f"{_emit_node(node.expr, policy=policy, parent_prec=Prec.IS + 1)} {kw}"
    return f"({s})" if parent_prec > Prec.IS else s


def _emit_is_distinct(node: IsDistinctNode, *, policy: bool, parent_prec: int) -> str:
    kw = "IS NOT DISTINCT FROM" if node.negated else "IS DISTINCT FROM"
    lhs = _emit_node(node.left, policy=policy, parent_prec=Prec.IS + 1)
    rhs = _emit_node(node.right, policy=policy, parent_prec=Prec.IS + 1)
    s = f"{lhs} {kw} {rhs}"
    return f"({s})" if parent_prec > Prec.IS else s


def _emit_func(
    node: FuncNode, *, policy: bool, parent_prec: int, _in_initplan: bool = False
) -> str:
    _ = parent_prec
    if (
        node.is_aggregate
        or node.is_window
        or node.distinct
        or node.order_by
        or node.within_group
        or node.star
    ):
        raise ValueError("DDL/policy expressions cannot contain window and aggregate clauses")
    if node.niladic:
        return node.name
    parts = [_emit_node(a, policy=policy, _in_initplan=_in_initplan) for a in node.args]
    parts.extend(
        f"{maybe_quote_ident(k)} => {_emit_node(v, policy=policy, _in_initplan=_in_initplan)}"
        for k, v in node.named_args
    )
    return f"{node.name}({', '.join(parts)})"


def _emit_subscript(
    node: SubscriptNode, *, policy: bool, parent_prec: int, _in_initplan: bool = False
) -> str:
    _ = parent_prec
    base = _emit_node(
        node.expr, policy=policy, parent_prec=Prec.SUBSCRIPT, _in_initplan=_in_initplan
    )
    if not isinstance(node.expr, ColNode) and not (base.startswith("(") and base.endswith(")")):
        base = f"({base})"
    if node.is_slice:
        lo = (
            _emit_node(node.index, policy=policy, _in_initplan=_in_initplan)
            if node.index is not None
            else ""
        )
        hi = (
            _emit_node(node.upper, policy=policy, _in_initplan=_in_initplan)
            if node.upper is not None
            else ""
        )
        return f"{base}[{lo}:{hi}]"
    assert node.index is not None
    idx = _emit_node(node.index, policy=policy, _in_initplan=_in_initplan)
    return f"{base}[{idx}]"


def _emit_cast(
    node: CastNode, *, policy: bool, parent_prec: int, _in_initplan: bool = False
) -> str:
    _ = parent_prec
    return (
        f"cast({_emit_node(node.expr, policy=policy, _in_initplan=_in_initplan)} "
        f"AS {PgType.parse(node.pg_type).sql})"
    )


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


def _format_collation(name: str) -> str:
    if name.startswith('"'):
        return name
    return ".".join(quote_ident(part) for part in name.split("."))


def _emit_collate(node: CollateNode, *, policy: bool, parent_prec: int) -> str:
    s = (
        f"{_emit_node(node.expr, policy=policy, parent_prec=Prec.COLLATE)} "
        f"COLLATE {_format_collation(node.collation)}"
    )
    return f"({s})" if parent_prec > Prec.COLLATE else s


def _emit_at_tz(node: AtTimeZoneNode, *, policy: bool, parent_prec: int) -> str:
    ex = _emit_node(node.expr, policy=policy, parent_prec=Prec.EXP)
    tz = _emit_node(node.tz, policy=policy, parent_prec=Prec.EXP)
    s = f"{ex} AT TIME ZONE {tz}"
    return f"({s})" if parent_prec > Prec.AT_TIME_ZONE else s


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
    # coverage-boundary: unreachable; policy compiler registered at import
    raise ValueError("Policy subquery is missing compiled policy SQL")  # pragma: no cover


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
    return f"{_emit_node(node.left, policy=policy, parent_prec=Prec.COMPARE + 1)} {kw} ({sql})"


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


_EMITTERS: dict[type[ExprNode], Callable[..., str]] = {
    ColNode: _emit_col,
    LitNode: _emit_lit,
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
    SubscriptNode: _emit_subscript,
}


def _is_current_setting_expr(node: ExprNode) -> bool:
    if isinstance(node, FuncNode):
        if node.name == "current_setting":
            return True
        if node.name == "nullif" and len(node.args) == 2:
            return _is_current_setting_expr(node.args[0])
    if isinstance(node, CastNode):
        return _is_current_setting_expr(node.expr)
    return False


def _emit_node(
    node: ExprNode, *, policy: bool, parent_prec: int = 0, _in_initplan: bool = False
) -> str:
    nt = type(node)
    if nt is ParamNode and policy:
        raise ValueError("parameter slots ($N) are not valid in RLS policy expressions")
    if nt in _FORBIDDEN_NODE_MSG:
        raise ValueError(_FORBIDDEN_NODE_MSG[nt])
    if policy and not _in_initplan and _is_current_setting_expr(node):
        inner = _emit_node(node, policy=True, parent_prec=0, _in_initplan=True)
        return f"(SELECT {inner})"
    emitter = _EMITTERS.get(nt)
    if emitter is None:
        raise ValueError(f"Unsupported expression node in DDL/policy SQL: {nt.__name__}")
    if nt in (FuncNode, CastNode, SubscriptNode):
        return emitter(node, policy=policy, parent_prec=parent_prec, _in_initplan=_in_initplan)
    return emitter(node, policy=policy, parent_prec=parent_prec)


def to_ddl_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic unqualified PostgreSQL DDL SQL."""
    return _emit_node(node, policy=False)


def to_policy_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic PostgreSQL RLS policy SQL."""
    return _emit_node(node, policy=True)


def _walk_nodes(node: ExprNode) -> list[ExprNode]:
    out: list[ExprNode] = []
    stack: list[ExprNode] = [node]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(cur.children())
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
