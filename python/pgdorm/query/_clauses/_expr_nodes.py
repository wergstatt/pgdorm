"""Typed AST child traversal and `pg_type` extraction helpers over `ExprNode`."""

from pgdorm.model import ExprNode


def child_expr_nodes(node: ExprNode) -> tuple[ExprNode, ...]:
    """Return immediate child `ExprNode`s of `node` via polymorphic `ExprNode.children()`."""
    return node.children()


def node_pg_type(node: ExprNode) -> str | None:
    """Return the PostgreSQL type tag carried on `node`, or `None` if untyped."""
    return node.node_pg_type()


__all__ = [
    "child_expr_nodes",
    "node_pg_type",
]
