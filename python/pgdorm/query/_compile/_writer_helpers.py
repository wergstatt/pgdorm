"""Static precedence tables and formatting helpers for `SqlWriter`."""

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from pgdorm.enums import FrameBoundKind
from pgdorm.model import (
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
    """Unwrap an `ExprNode`, `ExprBase`, or `ParamRef` to its `ExprNode`."""
    if isinstance(expr, (ExprNode, ExprBase)):
        return expr.to_expr_node()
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


def _emit_filter(w: _ExprWriterProto, n: FilterNode) -> str:
    return f"{w.render_expr(n.agg)} FILTER (WHERE {w.render_expr(n.predicate)})"


def _emit_cast(w: _ExprWriterProto, n: CastNode) -> str:
    return f"cast({w.render_expr(n.expr)} AS {PgType.parse(n.pg_type).sql})"


def _emit_extract(w: _ExprWriterProto, n: ExtractNode) -> str:
    return f"extract({n.field.value} FROM {w.render_expr(n.expr)})"


def _emit_tuple(w: _ExprWriterProto, n: TupleNode) -> str:
    return f"({', '.join(w.render_expr(it) for it in n.items)})"


def _emit_collate(w: _ExprWriterProto, n: CollateNode) -> str:
    return f'{w.render_expr(n.expr, parent_prec=90)} COLLATE "{n.collation}"'


def _emit_at_tz(w: _ExprWriterProto, n: AtTimeZoneNode) -> str:
    lhs = w.render_expr(n.expr, parent_prec=85)
    rhs = w.render_expr(n.tz, parent_prec=85)
    return f"{lhs} AT TIME ZONE {rhs}"


def _emit_table_row(w: _ExprWriterProto, n: TableRowNode) -> str:
    return quote_ident(w.alias_remap.get(n.table, n.table))


def _emit_excluded(_w: _ExprWriterProto, n: ExcludedNode) -> str:
    return f"EXCLUDED.{quote_ident(n.name)}"


def _emit_old_new(_w: _ExprWriterProto, n: OldNewNode) -> str:
    return f"{n.qualifier}.{quote_ident(n.name)}"


_SIMPLE_DISPATCH: dict[type[ExprNode], Callable[..., str]] = {
    FilterNode: _emit_filter,
    CastNode: _emit_cast,
    ExtractNode: _emit_extract,
    TupleNode: _emit_tuple,
    CollateNode: _emit_collate,
    AtTimeZoneNode: _emit_at_tz,
    TableRowNode: _emit_table_row,
    ExcludedNode: _emit_excluded,
    OldNewNode: _emit_old_new,
}


def emit_simple_nodes(w: _ExprWriterProto, n: ExprNode) -> str | None:
    """Render single-expression leaf/wrapper AST nodes via static dispatch."""
    fn = _SIMPLE_DISPATCH.get(type(n))
    return fn(w, n) if fn is not None else None
