"""Static precedence tables and formatting helpers for `SqlWriter`."""

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from pgdorm.enums import FrameBoundKind
from pgdorm.model import (
    AliasedExpr,
    AtTimeZoneNode,
    CastNode,
    CollateNode,
    ExcludedNode,
    ExprBase,
    ExprNode,
    ExtractNode,
    FilterNode,
    OldNewNode,
    ParamNode,
    ParamRef,
    PgType,
    TableRowNode,
    TupleNode,
    UntypedParamRef,
)
from pgdorm.query._clauses import quote_ident, quote_sql_str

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


class _ExprWriterProto(Protocol):
    alias_remap: dict[str, str]

    def render_expr(
        self,
        expr: object,
        *,
        parent_prec: int = 0,
        right_side: bool = False,
        use_cache: bool = False,
    ) -> str: ...


type _SimpleHandler = Callable[[_ExprWriterProto, ExprNode], str]
_SIMPLE_DISPATCH: dict[type[ExprNode], _SimpleHandler] = {
    FilterNode: lambda w, n: f"{w.render_expr(n.agg)} FILTER (WHERE {w.render_expr(n.predicate)})",  # ty: ignore[missing-attribute]
    CastNode: lambda w, n: f"cast({w.render_expr(n.expr)} AS {PgType.parse(n.pg_type).sql})",  # ty: ignore[missing-attribute]
    ExtractNode: lambda w, n: f"extract({n.field.value} FROM {w.render_expr(n.expr)})",  # ty: ignore[missing-attribute]
    TupleNode: lambda w, n: f"({', '.join(w.render_expr(it) for it in n.items)})",  # ty: ignore[missing-attribute]
    CollateNode: lambda w, n: f'{w.render_expr(n.expr, parent_prec=90)} COLLATE "{n.collation}"',  # ty: ignore[missing-attribute]
    AtTimeZoneNode: lambda w, n: (
        f"{w.render_expr(n.expr, parent_prec=85)} AT TIME ZONE "  # ty: ignore[missing-attribute]
        f"{w.render_expr(n.tz, parent_prec=85)}"  # ty: ignore[missing-attribute]
    ),
    TableRowNode: lambda w, n: quote_ident(w.alias_remap.get(n.table, n.table)),  # ty: ignore[missing-attribute]
    ExcludedNode: lambda _w, n: f"EXCLUDED.{quote_ident(n.name)}",  # ty: ignore[missing-attribute]
    OldNewNode: lambda _w, n: f"{n.qualifier}.{quote_ident(n.name)}",  # ty: ignore[missing-attribute]
}


def emit_simple_nodes(w: _ExprWriterProto, n: ExprNode) -> str | None:
    """Render single-expression leaf/wrapper AST nodes via static dispatch."""
    fn = _SIMPLE_DISPATCH.get(type(n))
    return fn(w, n) if fn is not None else None
