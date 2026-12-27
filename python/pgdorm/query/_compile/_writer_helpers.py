"""Static precedence tables and formatting helpers for `SqlWriter`."""

from decimal import Decimal

from pgdorm.enums import FrameBoundKind
from pgdorm.model import (
    AliasedExpr,
    ExprBase,
    ExprNode,
    ParamNode,
    ParamRef,
    UntypedParamRef,
)
from pgdorm.query._clauses import quote_sql_str

BINOP_PREC: dict[str, int] = {
    "OR": 10,
    "AND": 20,
    "=": 50,
    "<>": 50,
    "!=": 50,
    "<": 50,
    "<=": 50,
    ">": 50,
    ">=": 50,
    "@>": 55,
    "<@": 55,
    "&&": 55,
    "@@": 55,
    "||": 60,
    "->": 60,
    "->>": 60,
    "#?": 60,
    "?": 60,
    "?|": 60,
    "?&": 60,
    "+": 70,
    "-": 70,
    "*": 80,
    "/": 80,
    "%": 80,
}

FRAME_BOUND_SQL: dict[FrameBoundKind, str] = {
    FrameBoundKind.UNBOUNDED_PRECEDING: "UNBOUNDED PRECEDING",
    FrameBoundKind.CURRENT_ROW: "CURRENT ROW",
    FrameBoundKind.UNBOUNDED_FOLLOWING: "UNBOUNDED FOLLOWING",
}


def unwrap_expr_node(expr: object) -> ExprNode:
    """Unwrap an `ExprNode`, `AliasedExpr`, `ExprBase`, or `ParamRef` to its `ExprNode`."""
    if isinstance(expr, ExprNode):
        return expr
    if isinstance(expr, (AliasedExpr, ExprBase)):
        return expr.node
    if isinstance(expr, ParamRef):
        return ParamNode(name=expr.name, pg_type=expr.pg_type, binder=expr._slot_binder())
    if isinstance(expr, UntypedParamRef):
        return ParamNode(name=expr.name, pg_type="text")
    raise TypeError(f"Expected Expr or ExprNode, got {type(expr).__name__}")


def maybe_paren(sql: str, my_prec: int, parent_prec: int) -> str:
    """Parenthesize `sql` when its precedence is strictly lower than `parent_prec`."""
    return f"({sql})" if my_prec < parent_prec else sql


def format_inline_lit(value: object) -> str:
    """Format a Python scalar literal inline for DDL/policy SQL."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return quote_sql_str(str(value))


def indent_sql(sql: str, spaces: int = 2) -> str:
    """Indent every non-empty line of `sql` by `spaces` spaces."""
    pad = " " * spaces
    return "\n".join(f"{pad}{line}" if line else "" for line in sql.splitlines())
