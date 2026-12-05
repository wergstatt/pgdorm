from collections.abc import Sequence

from pgdorm.enums import GroupByKind
from pgdorm.model import (
    ColBase,
    Expr,
    ExprArg,
    ExprBase,
    JsonValue,
    OrderSpec,
    PgValue,
    QueryBuildError,
    ValueExpr,
    coalesce,
    greatest,
    least,
    make_func_expr,
    make_lit_expr,
    nullif,
)
from pgdorm.query._agg import GroupBySpec, _col_or_expr_to_rust

__all__ = [
    "array_agg",
    "bool_and",
    "bool_or",
    "coalesce",
    "cube",
    "greatest",
    "grouping_sets",
    "jsonb_agg",
    "least",
    "nullif",
    "percentile_cont",
    "percentile_disc",
    "string_agg",
]


def _normalize_order_by(
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> tuple[OrderSpec, ...]:
    items = (order_by,) if isinstance(order_by, (OrderSpec, ColBase)) else tuple(order_by)
    return tuple(o if isinstance(o, OrderSpec) else o.asc() for o in items)


def array_agg[T: PgValue](
    expr: ValueExpr[T],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[list[T] | None]:
    """Emit PostgreSQL `array_agg([DISTINCT] expr [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    in_ty = expr.pg_type if isinstance(expr, ColBase) else None
    return make_func_expr(
        "array_agg",
        (expr,),
        pg_type=f"{in_ty}[]" if in_ty is not None else None,
        distinct=distinct,
        filter_expr=filter,
        agg_order_by=order_by,
    )


def string_agg(
    expr: ValueExpr[str] | ValueExpr[str | None],
    sep: str | ValueExpr[str],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[str | None]:
    """Emit PostgreSQL `string_agg([DISTINCT] expr, sep [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    return make_func_expr(
        "string_agg",
        (expr, sep),
        pg_type="text",
        distinct=distinct,
        filter_expr=filter,
        agg_order_by=order_by,
    )


def jsonb_agg(
    expr: ExprArg,
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[JsonValue | None]:
    """Emit PostgreSQL `jsonb_agg([DISTINCT] expr [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    return make_func_expr(
        "jsonb_agg",
        (expr,),
        pg_type="jsonb",
        distinct=distinct,
        filter_expr=filter,
        agg_order_by=order_by,
    )


def bool_and(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: Expr[bool] | None = None
) -> Expr[bool | None]:
    """Emit PostgreSQL `bool_and(expr) [FILTER (WHERE ...)]`."""
    return make_func_expr("bool_and", (expr,), pg_type="bool", filter_expr=filter)


def bool_or(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: Expr[bool] | None = None
) -> Expr[bool | None]:
    """Emit PostgreSQL `bool_or(expr) [FILTER (WHERE ...)]`."""
    return make_func_expr("bool_or", (expr,), pg_type="bool", filter_expr=filter)


def percentile_cont(
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[float | None]:
    """Emit PostgreSQL `percentile_cont(fraction) WITHIN GROUP (ORDER BY ...)`."""
    arg: ExprArg = (
        make_lit_expr(fraction, pg_type="float8") if isinstance(fraction, float) else fraction
    )
    return make_func_expr(
        "percentile_cont",
        (arg,),
        pg_type="float8",
        within_group=_normalize_order_by(order_by),
    )


def percentile_disc[T: PgValue](
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[T | None]:
    """Emit PostgreSQL `percentile_disc(fraction) WITHIN GROUP (ORDER BY ...)`."""
    arg: ExprArg = (
        make_lit_expr(fraction, pg_type="float8") if isinstance(fraction, float) else fraction
    )
    return make_func_expr(
        "percentile_disc",
        (arg,),
        within_group=_normalize_order_by(order_by),
    )


def cube(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec:
    """Emit PostgreSQL `GROUP BY CUBE(...)`."""
    return GroupBySpec(
        kind=GroupByKind.CUBE, sets=(tuple(_col_or_expr_to_rust(c) for c in (first, *rest)),)
    )


def grouping_sets(*sets: Sequence[ColBase | ExprBase]) -> GroupBySpec:
    """Emit PostgreSQL `GROUP BY GROUPING SETS ((...), ...)`."""
    if not sets:
        raise QueryBuildError("pg.grouping_sets(...) requires at least one grouping set")
    return GroupBySpec(
        kind=GroupByKind.GROUPING_SETS,
        sets=tuple(tuple(_col_or_expr_to_rust(c) for c in s) for s in sets),
    )
