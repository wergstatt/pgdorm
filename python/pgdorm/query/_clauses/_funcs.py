from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import overload

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind
from pgdorm.model import (
    BoolPredicate,
    Col,
    ColBase,
    Expr,
    ExprArg,
    ExprBase,
    FuncCallOptions,
    JsonValue,
    OrderByArg,
    OrderSpec,
    PgValue,
    QueryBuildError,
    RegConfig,
    TypedOperand,
    ValueExpr,
    build_func_expr,
    cast,
    coerce_bool_predicate,
    make_lit_expr,
)


def _agg_filter(filter_expr: BoolPredicate | None, fn_name: str) -> Expr[bool] | None:
    return (
        None
        if filter_expr is None
        else coerce_bool_predicate(filter_expr, context=f"{fn_name}(filter=...)")
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]


def _excluded_raw(col: ColBase) -> Expr[PgValue]:
    return Expr(RustExpr.excluded(col.name), pg_type=col.pg_type)


def excluded[T](col: Col[T]) -> Expr[T]:
    """Reference the proposed `EXCLUDED.<col>` row inside `ON CONFLICT DO UPDATE` (E3)."""
    return Expr(RustExpr.excluded(col.name), pg_type=col.pg_type)


def count(
    col: ColBase | ExprBase | None = None,
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int]:
    filt = _agg_filter(filter, "count")
    if col is None:
        return build_func_expr(
            "count",
            [Expr(RustExpr.star())],
            options=FuncCallOptions(pg_type="int8", filter_expr=filt),
        )
    return build_func_expr(
        "count",
        [col],
        options=FuncCallOptions(pg_type="int8", distinct=distinct, filter_expr=filt),
    )


_SUM_RESULT_TYPES: frozendict[str, str] = frozendict(
    {
        "int2": "int8",
        "int4": "int8",
        "int8": "numeric",
    }
)


@overload
def sum(
    col: Col[Decimal] | Expr[Decimal] | Col[Decimal | None] | Expr[Decimal | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...


@overload
def sum(
    col: Col[int] | Expr[int] | Col[int | None] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int | Decimal | None]: ...


@overload
def sum(
    col: Col[float] | Expr[float] | Col[float | None] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...


def sum(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> ExprBase:
    in_ty = col.pg_type if isinstance(col, ColBase) else col._pg_type
    pg_ty = _SUM_RESULT_TYPES.get(in_ty, in_ty) if in_ty is not None else None
    return build_func_expr(
        "sum",
        [col],
        options=FuncCallOptions(
            pg_type=pg_ty, distinct=distinct, filter_expr=_agg_filter(filter, "sum")
        ),
    )


def avg(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]:
    return build_func_expr(
        "avg",
        [col],
        options=FuncCallOptions(
            pg_type="numeric", distinct=distinct, filter_expr=_agg_filter(filter, "avg")
        ),
    )


def _col_pg_type(expr: object) -> str | None:
    return expr.pg_type if isinstance(expr, ColBase) else None


def min[T: PgValue](col: ValueExpr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]:
    return build_func_expr(
        "min",
        [col],
        options=FuncCallOptions(pg_type=_col_pg_type(col), filter_expr=_agg_filter(filter, "min")),
    )


def max[T: PgValue](col: ValueExpr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]:
    return build_func_expr(
        "max",
        [col],
        options=FuncCallOptions(pg_type=_col_pg_type(col), filter_expr=_agg_filter(filter, "max")),
    )


def grouping(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> Expr[int]:
    return build_func_expr("grouping", (first, *rest), options=FuncCallOptions(pg_type="int4"))


def rollup(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec:
    return GroupBySpec(
        kind=GroupByKind.ROLLUP, sets=(tuple(c._to_rust_value() for c in (first, *rest)),)
    )


def row_number() -> Expr[int]:
    return build_func_expr("row_number", (), options=FuncCallOptions(pg_type="int8"))


def rank() -> Expr[int]:
    return build_func_expr("rank", (), options=FuncCallOptions(pg_type="int8"))


def dense_rank() -> Expr[int]:
    return build_func_expr("dense_rank", (), options=FuncCallOptions(pg_type="int8"))


def percent_rank() -> Expr[float]:
    return build_func_expr("percent_rank", (), options=FuncCallOptions(pg_type="float8"))


def cume_dist() -> Expr[float]:
    return build_func_expr("cume_dist", (), options=FuncCallOptions(pg_type="float8"))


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
    return build_func_expr(fn_name, args, options=FuncCallOptions(pg_type=_col_pg_type(col)))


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
    return build_func_expr("first_value", [col], options=FuncCallOptions(pg_type=_col_pg_type(col)))


def last_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    return build_func_expr("last_value", [col], options=FuncCallOptions(pg_type=_col_pg_type(col)))


def _normalize_order_by(order_by: OrderByArg) -> tuple[OrderSpec, ...]:
    items = (
        tuple(order_by)
        if isinstance(order_by, Sequence) and not isinstance(order_by, (OrderSpec, ExprBase))
        else (order_by,)
    )
    return tuple(o if isinstance(o, OrderSpec) else o.asc() for o in items)


def array_agg[T: PgValue](
    expr: ValueExpr[T],
    *,
    distinct: bool = False,
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[list[T] | None]:
    """Emit PostgreSQL `array_agg([DISTINCT] expr [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    in_ty = _col_pg_type(expr)
    return build_func_expr(
        "array_agg",
        (expr,),
        options=FuncCallOptions(
            pg_type=f"{in_ty}[]" if in_ty is not None else None,
            distinct=distinct,
            filter_expr=_agg_filter(filter, "array_agg"),
            agg_order_by=_normalize_order_by(order_by),
        ),
    )


def string_agg(
    expr: ValueExpr[str] | ValueExpr[str | None],
    sep: str | ValueExpr[str],
    *,
    distinct: bool = False,
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[str | None]:
    """Emit PostgreSQL `string_agg([DISTINCT] expr, sep [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    return build_func_expr(
        "string_agg",
        (expr, sep),
        options=FuncCallOptions(
            pg_type="text",
            distinct=distinct,
            filter_expr=_agg_filter(filter, "string_agg"),
            agg_order_by=_normalize_order_by(order_by),
        ),
    )


def jsonb_agg(
    expr: ExprArg,
    *,
    distinct: bool = False,
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[JsonValue | None]:
    """Emit PostgreSQL `jsonb_agg([DISTINCT] expr [ORDER BY ...]) [FILTER (WHERE ...)]`."""
    return build_func_expr(
        "jsonb_agg",
        (expr,),
        options=FuncCallOptions(
            pg_type="jsonb",
            distinct=distinct,
            filter_expr=_agg_filter(filter, "jsonb_agg"),
            agg_order_by=_normalize_order_by(order_by),
        ),
    )


def bool_and(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: BoolPredicate | None = None
) -> Expr[bool | None]:
    """Emit PostgreSQL `bool_and(expr) [FILTER (WHERE ...)]`."""
    return build_func_expr(
        "bool_and",
        (expr,),
        options=FuncCallOptions(pg_type="bool", filter_expr=_agg_filter(filter, "bool_and")),
    )


def bool_or(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: BoolPredicate | None = None
) -> Expr[bool | None]:
    """Emit PostgreSQL `bool_or(expr) [FILTER (WHERE ...)]`."""
    return build_func_expr(
        "bool_or",
        (expr,),
        options=FuncCallOptions(pg_type="bool", filter_expr=_agg_filter(filter, "bool_or")),
    )


def _percentile_arg(fraction: float | ValueExpr[float]) -> ExprArg:
    return make_lit_expr(fraction, pg_type="float8") if isinstance(fraction, float) else fraction


def percentile_cont(
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderByArg,
) -> Expr[float | None]:
    """Emit PostgreSQL `percentile_cont(fraction) WITHIN GROUP (ORDER BY ...)`."""
    return build_func_expr(
        "percentile_cont",
        (_percentile_arg(fraction),),
        options=FuncCallOptions(pg_type="float8", within_group=_normalize_order_by(order_by)),
    )


def percentile_disc[T: PgValue](
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderByArg,
) -> Expr[T | None]:
    """Emit PostgreSQL `percentile_disc(fraction) WITHIN GROUP (ORDER BY ...)`."""
    return build_func_expr(
        "percentile_disc",
        (_percentile_arg(fraction),),
        options=FuncCallOptions(within_group=_normalize_order_by(order_by)),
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


def ts_headline(
    doc: ExprArg,
    query: ExprArg,
    *,
    config: str | RegConfig | None = None,
    options: str | None = None,
) -> Expr[str]:
    """Emit PostgreSQL `ts_headline([config::regconfig, ]doc, query[, options])`."""
    args: list[ExprArg] = []
    if config is not None:
        args.append(cast(config, RegConfig))
    args.extend((doc, query))
    if options is not None:
        args.append(make_lit_expr(options, pg_type="text"))
    return build_func_expr("ts_headline", args, options=FuncCallOptions(pg_type="text"))


def current_user() -> Expr[str]:
    """Emit parentheseless SQL-standard `current_user` session role expression."""
    return Expr(RustExpr.sql_keyword("current_user"), pg_type="name")


def session_user() -> Expr[str]:
    """Emit parentheseless SQL-standard `session_user` login role expression."""
    return Expr(RustExpr.sql_keyword("session_user"), pg_type="name")


def current_role() -> Expr[str]:
    """Emit parentheseless SQL-standard `current_role` session role expression."""
    return Expr(RustExpr.sql_keyword("current_role"), pg_type="name")


def current_schema() -> Expr[str | None]:
    """Emit parentheseless SQL-standard `current_schema` active schema expression."""
    return Expr(RustExpr.sql_keyword("current_schema"), pg_type="name")


def current_catalog() -> Expr[str]:
    """Emit parentheseless SQL-standard `current_catalog` active database expression."""
    return Expr(RustExpr.sql_keyword("current_catalog"), pg_type="name")
