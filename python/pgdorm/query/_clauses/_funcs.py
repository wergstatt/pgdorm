"""Typed aggregate, ordered-set, window, FTS, sequence, and niladic SQL function builders."""

from collections.abc import Sequence
from decimal import Decimal
from typing import cast, overload

from pgdorm.model import (
    BoolPredicate,
    CastNode,
    ColBase,
    CurrvalNode,
    Expr,
    ExprBase,
    ExprNode,
    FilterNode,
    FuncNode,
    JsonValue,
    LitNode,
    OrderSpec,
    ParamNode,
    ParamRef,
    QueryBuildError,
    TableInfo,
    UntypedParamRef,
    coerce_bool_predicate,
)


def _to_node(val: object, *, pg_type: str | None = None) -> ExprNode:
    if isinstance(val, ExprBase):
        return val.node
    if isinstance(val, ParamRef):
        return ParamNode(name=val.name, pg_type=val.pg_type, binder=val._slot_binder())
    if isinstance(val, UntypedParamRef):
        return ParamNode(name=val.name, pg_type=pg_type or "text")
    return LitNode(value=val, pg_type=pg_type, is_null_lit=val is None)


def _normalize_order_specs(
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None,
) -> tuple[OrderSpec, ...]:
    if order_by is None:
        return ()
    items = (order_by,) if isinstance(order_by, (OrderSpec, ExprBase)) else tuple(order_by)
    out: list[OrderSpec] = []
    for item in items:
        if isinstance(item, OrderSpec):
            out.append(item)
        elif isinstance(item, ExprBase):
            out.append(OrderSpec(expr=item, descending=False))
        else:
            raise QueryBuildError(f"order_by expects OrderSpec or Expr, got {type(item).__name__}")
    return tuple(out)


def _wrap_filter(node: ExprNode, filter_pred: BoolPredicate | None) -> ExprNode:
    if filter_pred is None:
        return node
    pred = coerce_bool_predicate(filter_pred, context="aggregate filter=")
    return FilterNode(agg=node, predicate=pred.node)


def _expr_pg_type(expr: object) -> str | None:
    if isinstance(expr, ColBase):
        return expr.pg_type
    return expr._pg_type if isinstance(expr, ExprBase) else None


def _sum_result_pg_type(operand_pg_type: str | None) -> str:
    if operand_pg_type in ("int2", "smallint", "int4", "integer", "int"):
        return "int8"
    if operand_pg_type in ("int8", "bigint", "numeric"):
        return "numeric"
    if operand_pg_type in ("float4", "real"):
        return "float4"
    if operand_pg_type in ("float8", "double precision"):
        return "float8"
    if operand_pg_type == "interval":
        return "interval"
    return operand_pg_type or "numeric"


def _avg_result_pg_type(operand_pg_type: str | None) -> str:
    if operand_pg_type in ("float4", "real", "float8", "double precision"):
        return "float8"
    if operand_pg_type == "interval":
        return "interval"
    return "numeric"


def count(
    expr: ExprBase | None = None,
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int]:
    """SQL `count(*)` or `count([DISTINCT] expr) [FILTER (WHERE ...)]`."""
    if expr is None:
        if distinct:
            raise QueryBuildError("count(distinct=True) requires an explicit column or expression")
        node: ExprNode = FuncNode(name="count", star=True, is_aggregate=True)
    else:
        node = FuncNode(name="count", args=(expr.node,), distinct=distinct, is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type="int8")


@overload
def sum(
    expr: Expr[Decimal] | Expr[Decimal | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...
@overload
def sum(
    expr: Expr[float] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...
@overload
def sum(
    expr: Expr[int] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int | Decimal | None]: ...
def sum(
    expr: ExprBase, *, distinct: bool = False, filter: BoolPredicate | None = None
) -> Expr[Decimal | None] | Expr[float | None] | Expr[int | Decimal | None]:
    """SQL `sum([DISTINCT] expr) [FILTER (WHERE ...)]` with PG type widening."""
    pg_t = _sum_result_pg_type(_expr_pg_type(expr))
    node = FuncNode(name="sum", args=(expr.node,), distinct=distinct, is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type=pg_t)


@overload
def avg(
    expr: Expr[Decimal] | Expr[Decimal | None] | Expr[int] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...
@overload
def avg(
    expr: Expr[float] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...
@overload
def avg(
    expr: ExprBase, *, distinct: bool = False, filter: BoolPredicate | None = None
) -> Expr[Decimal | float | None]: ...
def avg(
    expr: ExprBase, *, distinct: bool = False, filter: BoolPredicate | None = None
) -> Expr[Decimal | None] | Expr[float | None] | Expr[Decimal | float | None]:
    """SQL `avg([DISTINCT] expr) [FILTER (WHERE ...)]`."""
    pg_t = _avg_result_pg_type(_expr_pg_type(expr))
    node = FuncNode(name="avg", args=(expr.node,), distinct=distinct, is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type=pg_t)


def min[T](
    expr: Expr[T],
    *,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]:
    """SQL `min(expr) [FILTER (WHERE ...)]`."""
    node = FuncNode(name="min", args=(expr.node,), is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type=_expr_pg_type(expr))


def max[T](
    expr: Expr[T],
    *,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]:
    """SQL `max(expr) [FILTER (WHERE ...)]`."""
    node = FuncNode(name="max", args=(expr.node,), is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type=_expr_pg_type(expr))


def _wrap_default(node: ExprNode, default: object, *, pg_type: str) -> ExprNode:
    if default is None:
        return node
    return FuncNode(name="coalesce", args=(node, _to_node(default, pg_type=pg_type)))


@overload
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: None = None,
) -> Expr[list[T] | None]: ...
@overload
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: Sequence[T] | Expr[list[T]] | ParamRef[Sequence[T]],
) -> Expr[list[T]]: ...
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: object = None,
) -> Expr[list[T]] | Expr[list[T] | None]:
    """SQL `array_agg([DISTINCT] expr [ORDER BY ...]) [FILTER]`, optional `COALESCE`."""
    elem_t = _expr_pg_type(expr) or "text"
    arr_t = elem_t if elem_t.endswith("[]") else f"{elem_t}[]"
    node = FuncNode(
        name="array_agg",
        args=(expr.node,),
        distinct=distinct,
        order_by=_normalize_order_specs(order_by),
        is_aggregate=True,
    )
    return Expr(_wrap_default(_wrap_filter(node, filter), default, pg_type=arr_t), pg_type=arr_t)


@overload
def string_agg(
    expr: Expr[str] | Expr[str | None],
    delimiter: str | Expr[str] | ParamRef[str] | UntypedParamRef,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: None = None,
) -> Expr[str | None]: ...
@overload
def string_agg(
    expr: Expr[str] | Expr[str | None],
    delimiter: str | Expr[str] | ParamRef[str] | UntypedParamRef,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: str | Expr[str] | ParamRef[str],
) -> Expr[str]: ...
def string_agg(
    expr: Expr[str] | Expr[str | None],
    delimiter: str | Expr[str] | ParamRef[str] | UntypedParamRef,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: object = None,
) -> Expr[str] | Expr[str | None]:
    """SQL `string_agg([DISTINCT] expr, delimiter [ORDER BY ...]) [FILTER]`, optional `COALESCE`."""
    delim_node = _to_node(delimiter, pg_type="text")
    node = FuncNode(
        name="string_agg",
        args=(expr.node, delim_node),
        distinct=distinct,
        order_by=_normalize_order_specs(order_by),
        is_aggregate=True,
    )
    return Expr(_wrap_default(_wrap_filter(node, filter), default, pg_type="text"), pg_type="text")


@overload
def jsonb_agg(
    expr: ExprBase,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: None = None,
) -> Expr[list[JsonValue] | None]: ...
@overload
def jsonb_agg(
    expr: ExprBase,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: Sequence[JsonValue] | Expr[list[JsonValue]] | ParamRef[Sequence[JsonValue]],
) -> Expr[list[JsonValue]]: ...
def jsonb_agg(
    expr: ExprBase,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
    default: (
        Sequence[JsonValue] | Expr[list[JsonValue]] | ParamRef[Sequence[JsonValue]] | None
    ) = None,
) -> Expr[list[JsonValue]] | Expr[list[JsonValue] | None]:
    """SQL `jsonb_agg([DISTINCT] expr [ORDER BY ...]) [FILTER]`, optional `COALESCE`."""
    node = FuncNode(
        name="jsonb_agg",
        args=(expr.node,),
        distinct=distinct,
        order_by=_normalize_order_specs(order_by),
        is_aggregate=True,
    )
    return Expr(
        _wrap_default(_wrap_filter(node, filter), default, pg_type="jsonb"), pg_type="jsonb"
    )


def bool_and(
    expr: BoolPredicate,
    *,
    filter: BoolPredicate | None = None,
) -> Expr[bool | None]:
    """SQL `bool_and(expr) [FILTER (WHERE ...)]`."""
    pred = coerce_bool_predicate(expr, context="bool_and()")
    node = FuncNode(name="bool_and", args=(pred.node,), is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type="bool")


def bool_or(
    expr: BoolPredicate,
    *,
    filter: BoolPredicate | None = None,
) -> Expr[bool | None]:
    """SQL `bool_or(expr) [FILTER (WHERE ...)]`."""
    pred = coerce_bool_predicate(expr, context="bool_or()")
    node = FuncNode(name="bool_or", args=(pred.node,), is_aggregate=True)
    return Expr(_wrap_filter(node, filter), pg_type="bool")


def percentile_cont(
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]:
    """SQL `percentile_cont(fraction) WITHIN GROUP (ORDER BY ...)`."""
    raw_order = order_by if order_by is not None else within_group
    specs = _normalize_order_specs(raw_order) if raw_order is not None else ()
    if not specs:
        raise QueryBuildError("percentile_cont() requires a non-empty order_by=/within_group=")
    node = FuncNode(
        name="percentile_cont",
        args=(_to_node(fraction, pg_type="float8"),),
        within_group=specs,
        is_aggregate=True,
    )
    return Expr(_wrap_filter(node, filter), pg_type="float8")


def percentile_disc[T](
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    order_by: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]:
    """SQL `percentile_disc(fraction) WITHIN GROUP (ORDER BY ...)`."""
    raw_order = order_by if order_by is not None else within_group
    specs = _normalize_order_specs(raw_order) if raw_order is not None else ()
    if not specs:
        raise QueryBuildError("percentile_disc() requires a non-empty order_by=/within_group=")
    res_t = _expr_pg_type(specs[0].expr)
    node = FuncNode(
        name="percentile_disc",
        args=(_to_node(fraction, pg_type="float8"),),
        within_group=specs,
        is_aggregate=True,
    )
    return Expr(_wrap_filter(node, filter), pg_type=res_t)


def _win_fn(name: str, pg_type: str) -> Expr[int]:
    return Expr(FuncNode(name=name, is_window=True), pg_type=pg_type)


def row_number() -> Expr[int]:
    """SQL `row_number()` window function."""
    return _win_fn("row_number", "int8")


def rank() -> Expr[int]:
    """SQL `rank()` window function."""
    return _win_fn("rank", "int8")


def dense_rank() -> Expr[int]:
    """SQL `dense_rank()` window function."""
    return _win_fn("dense_rank", "int8")


def percent_rank() -> Expr[float]:
    """SQL `percent_rank()` window function."""
    return Expr(FuncNode(name="percent_rank", is_window=True), pg_type="float8")


def cume_dist() -> Expr[float]:
    """SQL `cume_dist()` window function."""
    return Expr(FuncNode(name="cume_dist", is_window=True), pg_type="float8")


def _lag_or_lead[T](
    fn_name: str,
    expr: Expr[T],
    offset: int | Expr[int] | ParamRef[int] | None,
    default: object | None,
) -> Expr[T | None]:
    pg_t = _expr_pg_type(expr)
    args: list[ExprNode] = [expr.node]
    if offset is not None or default is not None:
        off_val = 1 if offset is None else offset
        args.append(_to_node(off_val, pg_type="int4"))
    if default is not None:
        args.append(_to_node(default, pg_type=pg_t))
    return Expr(FuncNode(name=fn_name, args=tuple(args), is_window=True), pg_type=pg_t)


def lag[T](
    expr: Expr[T],
    offset: int | Expr[int] | ParamRef[int] | None = None,
    default: T | Expr[T] | ParamRef[T] | None = None,
) -> Expr[T | None]:
    """SQL `lag(expr [, offset [, default]])` window function."""
    return _lag_or_lead("lag", expr, offset, default)


def lead[T](
    expr: Expr[T],
    offset: int | Expr[int] | ParamRef[int] | None = None,
    default: T | Expr[T] | ParamRef[T] | None = None,
) -> Expr[T | None]:
    """SQL `lead(expr [, offset [, default]])` window function."""
    return _lag_or_lead("lead", expr, offset, default)


def first_value[T](expr: Expr[T]) -> Expr[T | None]:
    """SQL `first_value(expr)` window function."""
    return Expr(
        FuncNode(name="first_value", args=(expr.node,), is_window=True), pg_type=_expr_pg_type(expr)
    )


def last_value[T](expr: Expr[T]) -> Expr[T | None]:
    """SQL `last_value(expr)` window function."""
    return Expr(
        FuncNode(name="last_value", args=(expr.node,), is_window=True), pg_type=_expr_pg_type(expr)
    )


def ts_headline(
    document: Expr[str] | Expr[str | None],
    query: ExprBase,
    *,
    config: str | ExprBase | None = None,
    options: str | Expr[str] | None = None,
) -> Expr[str]:
    """SQL `ts_headline([config,] document, query [, options])`."""
    args: list[ExprNode] = []
    if config is not None:
        if isinstance(config, str):
            args.append(CastNode(expr=LitNode(value=config, pg_type="text"), pg_type="regconfig"))
        else:
            args.append(_to_node(config, pg_type="regconfig"))
    args.append(document.node)
    args.append(query.node)
    if options is not None:
        args.append(_to_node(options, pg_type="text"))
    return Expr(FuncNode(name="ts_headline", args=tuple(args)), pg_type="text")


type CurrvalRef = int


def currval(col: ColBase) -> int:
    """SQL `currval(pg_get_serial_sequence('schema.table', 'col'))`."""
    if not isinstance(col, ColBase):
        raise TypeError(f"currval() expects a Col descriptor, got {type(col).__name__}")
    if col.owner is None:
        raise QueryBuildError(f"currval() requires a Table-bound column, got {col!r}")
    meta = TableInfo.try_of(col.owner)
    if meta is None or not meta.table:
        raise QueryBuildError(f"currval() requires a concrete Table column, got {col!r}")
    expr = Expr(
        CurrvalNode(schema=meta.schema, table=meta.table, column=col.name),
        pg_type="int8",
    )
    # typing-boundary: CurrvalRef sentinel typed as int for inline Table(fk=pgd.currval(...))
    return cast(int, expr)


def _niladic(name: str) -> Expr[str]:
    return Expr(FuncNode(name=name, niladic=True), pg_type="name")


def current_user() -> Expr[str]:
    return _niladic("CURRENT_USER")


def session_user() -> Expr[str]:
    return _niladic("SESSION_USER")


def current_role() -> Expr[str]:
    return _niladic("CURRENT_ROLE")


def current_schema() -> Expr[str | None]:
    return Expr(FuncNode(name="CURRENT_SCHEMA", niladic=True), pg_type="name")


def current_catalog() -> Expr[str]:
    return _niladic("CURRENT_CATALOG")
