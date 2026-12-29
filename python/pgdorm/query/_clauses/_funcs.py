"""Typed aggregate, ordered-set, window, FTS, sequence, and niladic SQL function builders."""

from collections.abc import Sequence
from decimal import Decimal
from typing import cast, overload

from pgdorm.model import (
    BoolPredicate,
    BoundExpr,
    CastNode,
    ColBase,
    CurrvalNode,
    Expr,
    ExprBase,
    ExprMeta,
    ExprNode,
    FilterNode,
    FuncNode,
    LitNode,
    OrderSpec,
    ParamNode,
    ParamRef,
    QueryBuildError,
    ServerDefault,
    TableInfo,
    UntypedParamRef,
    coerce_bool_predicate,
    is_range_pg_type,
    is_string_pg_type,
)


def _to_node(val: object, *, pg_type: str | None = None) -> ExprNode:
    if isinstance(val, ServerDefault):
        raise TypeError(
            "ServerDefault is only valid as a column DEFAULT (e.g. pgd.col(default=...)); "
            "use a SQL Expr (such as pgd.fn.now(), pgd.fn.current_date(), or pgd.func(...)) "
            "inside queries."
        )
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


type _Ord = OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None
type _StrArg = str | Expr[str] | ParamRef[str] | UntypedParamRef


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


def _preserve_source_expr[T](node: ExprNode, src: ExprBase) -> Expr[T]:
    pg_t = _expr_pg_type(src)
    binder = src._col_slot_binder()
    ext = src._raw_ext_schema()
    if (
        binder is not None
        or ext is not None
        or isinstance(src, ColBase)
        or src._source_col is not None
    ):
        return BoundExpr(
            node,
            pg_type=pg_t,
            meta=ExprMeta(source_col=src, col_binder=binder, ext_schema=ext),
        )
    return Expr(node, pg_type=pg_t)


def min[T](expr: Expr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]:
    """SQL `min(expr) [FILTER (WHERE ...)]`."""
    return _preserve_source_expr(
        _wrap_filter(FuncNode(name="min", args=(expr.node,), is_aggregate=True), filter),
        expr,
    )


def max[T](expr: Expr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]:
    """SQL `max(expr) [FILTER (WHERE ...)]`."""
    return _preserve_source_expr(
        _wrap_filter(FuncNode(name="max", args=(expr.node,), is_aggregate=True), filter),
        expr,
    )


def _wrap_default(node: ExprNode, default: object, *, pg_type: str) -> ExprNode:
    return (
        node
        if default is None
        else FuncNode(name="coalesce", args=(node, _to_node(default, pg_type=pg_type)))
    )


@overload
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
    default: None = None,
) -> Expr[list[T] | None]: ...
@overload
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
    default: Sequence[T] | Expr[list[T]] | ParamRef[Sequence[T]],
) -> Expr[list[T]]: ...
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: _Ord = None,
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
    delimiter: _StrArg,
    *,
    distinct: bool = False,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
    default: None = None,
) -> Expr[str | None]: ...
@overload
def string_agg(
    expr: Expr[str] | Expr[str | None],
    delimiter: _StrArg,
    *,
    distinct: bool = False,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
    default: str | Expr[str] | ParamRef[str],
) -> Expr[str]: ...
def string_agg(
    expr: Expr[str] | Expr[str | None],
    delimiter: _StrArg,
    *,
    distinct: bool = False,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
    default: object = None,
) -> Expr[str] | Expr[str | None]:
    """SQL `string_agg([DISTINCT] expr, delimiter [ORDER BY ...]) [FILTER]`, optional `COALESCE`."""
    node = FuncNode(
        name="string_agg",
        args=(expr.node, _to_node(delimiter, pg_type="text")),
        distinct=distinct,
        order_by=_normalize_order_specs(order_by),
        is_aggregate=True,
    )
    return Expr(_wrap_default(_wrap_filter(node, filter), default, pg_type="text"), pg_type="text")


def _bool_agg(name: str, expr: BoolPredicate, filter: BoolPredicate | None) -> Expr[bool | None]:
    pred = coerce_bool_predicate(expr, context=f"{name}()")
    return Expr(
        _wrap_filter(FuncNode(name=name, args=(pred.node,), is_aggregate=True), filter),
        pg_type="bool",
    )


def bool_and(expr: BoolPredicate, *, filter: BoolPredicate | None = None) -> Expr[bool | None]:
    """SQL `bool_and(expr) [FILTER (WHERE ...)]`."""
    return _bool_agg("bool_and", expr, filter)


def bool_or(expr: BoolPredicate, *, filter: BoolPredicate | None = None) -> Expr[bool | None]:
    """SQL `bool_or(expr) [FILTER (WHERE ...)]`."""
    return _bool_agg("bool_or", expr, filter)


def _percentile_node(
    name: str, fraction: object, within_group: _Ord, order_by: _Ord, filter: BoolPredicate | None
) -> tuple[ExprNode, tuple[OrderSpec, ...]]:
    raw_order = order_by if order_by is not None else within_group
    specs = _normalize_order_specs(raw_order) if raw_order is not None else ()
    if not specs:
        raise QueryBuildError(f"{name}() requires a non-empty order_by=/within_group=")
    node = FuncNode(
        name=name,
        args=(_to_node(fraction, pg_type="float8"),),
        within_group=specs,
        is_aggregate=True,
    )
    return _wrap_filter(node, filter), specs


def percentile_cont(
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: _Ord = None,
    order_by: _Ord = None,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]:
    """SQL `percentile_cont(fraction) WITHIN GROUP (ORDER BY ...)`."""
    node, _ = _percentile_node("percentile_cont", fraction, within_group, order_by, filter)
    return Expr(node, pg_type="float8")


def percentile_disc[T](
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    order_by: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]:
    """SQL `percentile_disc(fraction) WITHIN GROUP (ORDER BY ...)`."""
    node, specs = _percentile_node("percentile_disc", fraction, within_group, order_by, filter)
    return Expr(node, pg_type=_expr_pg_type(specs[0].expr))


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


def ntile(buckets: int | Expr[int] | ParamRef[int]) -> Expr[int]:
    """SQL `ntile(n)` window function (`n` bound as `int4`)."""
    return Expr(
        FuncNode(name="ntile", args=(_to_node(buckets, pg_type="int4"),), is_window=True),
        pg_type="int4",
    )


def nth_value[T](expr: Expr[T], n: int | Expr[int] | ParamRef[int]) -> Expr[T | None]:
    """SQL `nth_value(expr, n)` window function (`n` bound as `int4`)."""
    return Expr(
        FuncNode(
            name="nth_value",
            args=(expr.node, _to_node(n, pg_type="int4")),
            is_window=True,
        ),
        pg_type=_expr_pg_type(expr),
    )


def _validate_case_fold_expr(fn_name: str, expr: ExprBase) -> None:
    if not isinstance(expr, ExprBase):
        raise TypeError(f"fn.{fn_name}() expects a text Expr or Col, got {type(expr).__name__}")
    pg_t = _expr_pg_type(expr)
    if pg_t is None or is_string_pg_type(pg_t):
        return
    if is_range_pg_type(pg_t):
        raise TypeError(
            f"fn.{fn_name}() is for PostgreSQL text case-folding, not range/multirange "
            f"type {pg_t!r}; use expr.{fn_name}_bound() to extract range bounds."
        )
    raise TypeError(f"fn.{fn_name}() requires a text/string expression, got {pg_t!r}.")


@overload
def lower(expr: Expr[str]) -> Expr[str]: ...
@overload
def lower(expr: Expr[str | None]) -> Expr[str | None]: ...
def lower(expr: ExprBase) -> Expr[str] | Expr[str | None]:
    """SQL `lower(text)` string normalization function."""
    _validate_case_fold_expr("lower", expr)
    return Expr(FuncNode(name="lower", args=(expr.node,)), pg_type="text")


@overload
def upper(expr: Expr[str]) -> Expr[str]: ...
@overload
def upper(expr: Expr[str | None]) -> Expr[str | None]: ...
def upper(expr: ExprBase) -> Expr[str] | Expr[str | None]:
    """SQL `upper(text)` string normalization function."""
    _validate_case_fold_expr("upper", expr)
    return Expr(FuncNode(name="upper", args=(expr.node,)), pg_type="text")


_FLOAT_PG_TYPES = frozenset({"float4", "real", "float8", "double precision"})


@overload
def round(
    expr: Expr[Decimal],
    digits: int | Expr[int] | ParamRef[int] | None = None,
) -> Expr[Decimal]: ...
@overload
def round(
    expr: Expr[Decimal | None],
    digits: int | Expr[int] | ParamRef[int] | None = None,
) -> Expr[Decimal | None]: ...
@overload
def round(
    expr: Expr[int],
    digits: int | Expr[int] | ParamRef[int] | None = None,
) -> Expr[Decimal]: ...
@overload
def round(
    expr: Expr[int | None],
    digits: int | Expr[int] | ParamRef[int] | None = None,
) -> Expr[Decimal | None]: ...
@overload
def round(expr: Expr[float], digits: None = None) -> Expr[float]: ...
@overload
def round(expr: Expr[float | None], digits: None = None) -> Expr[float | None]: ...
def round(
    expr: ExprBase,
    digits: int | Expr[int] | ParamRef[int] | None = None,
) -> Expr[Decimal] | Expr[Decimal | None] | Expr[float] | Expr[float | None]:
    """SQL `round(x [, digits])` rounding function (`digits` bound as `int4`)."""
    op_t = _expr_pg_type(expr)
    if digits is not None:
        if op_t in _FLOAT_PG_TYPES:
            raise QueryBuildError(
                "PostgreSQL has no round(float8, integer); cast to numeric first with "
                "expr.cast('numeric', returns=Decimal)"
            )
        args: tuple[ExprNode, ...] = (expr.node, _to_node(digits, pg_type="int4"))
        res_t = "numeric"
    else:
        args = (expr.node,)
        res_t = "float8" if op_t in _FLOAT_PG_TYPES else "numeric"
    return Expr(FuncNode(name="round", args=args), pg_type=res_t)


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
