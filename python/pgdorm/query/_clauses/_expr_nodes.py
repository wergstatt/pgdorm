"""Typed AST child traversal and `pg_type` extraction helpers over `ExprNode`."""

from pgdorm.model import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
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
    ParamNode,
    SubqueryNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)


def child_expr_nodes(node: ExprNode) -> tuple[ExprNode, ...]:
    """Return immediate child `ExprNode`s of `node` without dynamic attribute probing."""
    res: tuple[ExprNode, ...] = ()
    if isinstance(node, (BinaryOpNode, CompareNode, IsDistinctNode, InAnyNode)):
        res = (node.left, node.right)
    elif isinstance(node, InSubqueryNode):
        res = (node.left,)
    elif isinstance(
        node, (IsNullNode, IsBoolNode, CastNode, CollateNode, AtTimeZoneNode, ExtractNode)
    ):
        res = (node.expr,)
    elif isinstance(node, LikeNode):
        res = (node.expr, node.pattern)
    elif isinstance(node, BetweenNode):
        res = (node.expr, node.low, node.high)
    elif isinstance(node, UnaryOpNode):
        res = (node.operand,)
    elif isinstance(node, FilterNode):
        res = (node.agg, node.predicate)
    elif isinstance(node, FuncNode):
        res = node.args
    elif isinstance(node, (BoolCombineNode, TupleNode)):
        res = node.items
    elif isinstance(node, CaseNode):
        parts = [c for pair in node.whens for c in pair]
        if node.else_expr is not None:
            parts.append(node.else_expr)
        res = tuple(parts)
    elif isinstance(node, WindowNode):
        res = (node.expr, *node.partition_by)
    return res


def node_pg_type(node: ExprNode) -> str | None:
    """Return the PostgreSQL type tag carried on `node`, or `None` if untyped."""
    if isinstance(node, (ColNode, LitNode, ParamNode, CastNode, SubqueryNode)):
        return node.pg_type
    return None


__all__ = [
    "child_expr_nodes",
    "node_pg_type",
]
