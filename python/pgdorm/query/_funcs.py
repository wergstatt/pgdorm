from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind
from pgdorm.model import (
    Col,
    ColBase,
    Expr,
    ExprArg,
    ExprBase,
    JsonValue,
    OrderSpec,
    PgValue,
    QueryBuildError,
    TypedOperand,
    ValueExpr,
    make_func_expr,
    make_lit_expr,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]


@overload
def col_ref[R: PgValue](name: str, *, table: str | None = None, returns: type[R]) -> Expr[R]: ...


@overload
def col_ref(name: str, *, table: str | None = None, returns: None = None) -> Expr[PgValue]: ...


def col_ref[R: PgValue](
    name: str, *, table: str | None = None, returns: type[R] | None = None
) -> Expr[R] | Expr[PgValue]:
    _ = returns
    return Expr(RustExpr.column(name, table), alias=name)


@overload
def excluded[T: PgValue](col: Col[T]) -> Expr[T]: ...


@overload
def excluded(col: ColBase) -> Expr[PgValue]: ...


def excluded(col: ColBase) -> ExprBase:
    """Reference the proposed `EXCLUDED.<col>` row inside `ON CONFLICT DO UPDATE` (E3)."""
    return Expr(RustExpr.excluded(col.name), pg_type=col.pg_type)


def count(
    col: ColBase | ExprBase | None = None,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[int]:
    if col is None:
        return make_func_expr("count", [Expr(RustExpr.star())], pg_type="int8", filter_expr=filter)
    return make_func_expr("count", [col], pg_type="int8", distinct=distinct, filter_expr=filter)


_SUM_RESULT_TYPES: frozendict[str, str] = frozendict(
    {
        "int2": "int8",
        "int4": "int8",
        "int8": "numeric",
    }
)


@overload
def sum(
    col: Col[Decimal] | Expr[Decimal],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[Decimal | None]: ...


@overload
def sum(
    col: Col[int] | Expr[int],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[int | Decimal | None]: ...


@overload
def sum(
    col: Col[float] | Expr[float],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[float | None]: ...


@overload
def sum(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[PgValue]: ...


def sum(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> ExprBase:
    in_ty = col.pg_type if isinstance(col, ColBase) else col._pg_type
    pg_ty = _SUM_RESULT_TYPES.get(in_ty, in_ty) if in_ty is not None else None
    return make_func_expr("sum", [col], pg_type=pg_ty, distinct=distinct, filter_expr=filter)


def avg(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[Decimal | None]:
    return make_func_expr("avg", [col], pg_type="numeric", distinct=distinct, filter_expr=filter)


def _col_pg_type(expr: object) -> str | None:
    return expr.pg_type if isinstance(expr, ColBase) else None


def min[T: PgValue](col: ValueExpr[T], *, filter: Expr[bool] | None = None) -> Expr[T | None]:
    return make_func_expr("min", [col], pg_type=_col_pg_type(col), filter_expr=filter)


def max[T: PgValue](col: ValueExpr[T], *, filter: Expr[bool] | None = None) -> Expr[T | None]:
    return make_func_expr("max", [col], pg_type=_col_pg_type(col), filter_expr=filter)


def grouping(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> Expr[int]:
    return make_func_expr("grouping", (first, *rest), pg_type="int4")


def rollup(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec:
    return GroupBySpec(
        kind=GroupByKind.ROLLUP, sets=(tuple(c._to_rust_value() for c in (first, *rest)),)
    )


def row_number() -> Expr[int]:
    return make_func_expr("row_number", (), pg_type="int8")


def rank() -> Expr[int]:
    return make_func_expr("rank", (), pg_type="int8")


def dense_rank() -> Expr[int]:
    return make_func_expr("dense_rank", (), pg_type="int8")


def _offset_window_fn[T: PgValue](
    fn_name: str,
    col: ValueExpr[T],
    offset: int | None,
    default: TypedOperand[T] | None,
) -> Expr[T | None]:
    args: list[ExprArg] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lag/lead(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    return make_func_expr(fn_name, args, pg_type=_col_pg_type(col))


def lag[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]:
    return _offset_window_fn("lag", col, offset, default)


def lead[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]:
    return _offset_window_fn("lead", col, offset, default)


def first_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    return make_func_expr("first_value", [col], pg_type=_col_pg_type(col))


def last_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    return make_func_expr("last_value", [col], pg_type=_col_pg_type(col))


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
    in_ty = _col_pg_type(expr)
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


def _percentile_arg(fraction: float | ValueExpr[float]) -> ExprArg:
    return make_lit_expr(fraction, pg_type="float8") if isinstance(fraction, float) else fraction


def percentile_cont(
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[float | None]:
    """Emit PostgreSQL `percentile_cont(fraction) WITHIN GROUP (ORDER BY ...)`."""
    return make_func_expr(
        "percentile_cont",
        (_percentile_arg(fraction),),
        pg_type="float8",
        within_group=_normalize_order_by(order_by),
    )


def percentile_disc[T: PgValue](
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[T | None]:
    """Emit PostgreSQL `percentile_disc(fraction) WITHIN GROUP (ORDER BY ...)`."""
    return make_func_expr(
        "percentile_disc",
        (_percentile_arg(fraction),),
        within_group=_normalize_order_by(order_by),
    )


def cube(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec:
    """Emit PostgreSQL `GROUP BY CUBE(...)`."""
    return GroupBySpec(
        kind=GroupByKind.CUBE, sets=(tuple(c._to_rust_value() for c in (first, *rest)),)
    )


def grouping_sets(*sets: Sequence[ColBase | ExprBase]) -> GroupBySpec:
    """Emit PostgreSQL `GROUP BY GROUPING SETS ((...), ...)`."""
    if not sets:
        raise QueryBuildError("pg.grouping_sets(...) requires at least one grouping set")
    return GroupBySpec(
        kind=GroupByKind.GROUPING_SETS,
        sets=tuple(tuple(c._to_rust_value() for c in s) for s in sets),
    )
