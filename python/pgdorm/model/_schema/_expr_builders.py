"""Stateless scalar expression helpers shared by `model/` DDL hooks and `query/`."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import overload

from pgdorm._compat import TypeForm
from pgdorm._pgdorm import RustExpr
from pgdorm.enums import ExtractField, _require_enum
from pgdorm.model._expr import (
    _FUNC_NAME_RE,
    UNSET,
    BoolPredicate,
    CustomType,
    Expr,
    ExprArg,
    ExprBase,
    OrderByArg,
    OrderSpec,
    ParamRef,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    TypedOperand,
    TypeFormLike,
    UnsetType,
    ValueExpr,
    _check_session_safe_func,
    _collect_subqueries,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _make_expr,
    _NoColOrigin,
    _normalize_order_by_arg,
    _resolve_cast_pg_type,
    _resolve_rust_sp,
    _SubqueryCarrierExpr,
    _to_rust_arg,
    _unary_expr,
    collect_slot_binders,
    reject_setting_in_expr,
    resolve_pg_type,
    validate_pg_type_name,
)
from pgdorm.model._fields import Col, ColBase


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncCallOptions:
    """Options controlling SQL function emission (`pg_type`, `distinct`, `filter`, ordering)."""

    pg_type: str | None = None
    distinct: bool = False
    filter_expr: Expr[bool] | None = None
    agg_order_by: Sequence[OrderSpec] = ()
    within_group: Sequence[OrderSpec] = ()


_DEFAULT_FUNC_OPTIONS = FuncCallOptions()


def build_func_expr[R = PgValue](
    name: str,
    args: Sequence[ExprArg],
    *,
    options: FuncCallOptions = _DEFAULT_FUNC_OPTIONS,
) -> Expr[R]:
    if not _FUNC_NAME_RE.match(name):
        raise ValueError(
            f"Invalid SQL function name {name!r}: must be a simple or schema-qualified identifier"
        )
    _check_session_safe_func(name, args)
    rust_args = tuple(_to_rust_arg(a) for a in args)
    filter_expr = options.filter_expr
    spec = _FuncCallSpec(
        name=name,
        args=rust_args,
        distinct=options.distinct,
        filter_expr=filter_expr._rust if filter_expr is not None else None,
        agg_order_by=tuple(options.agg_order_by) if options.agg_order_by else None,
        within_group=tuple(options.within_group) if options.within_group else None,
    )
    subs = _collect_subqueries(*args, filter_expr)
    binders = collect_slot_binders(*args, filter_expr, *options.agg_order_by, *options.within_group)
    if subs:
        return _SubqueryCarrierExpr(
            spec.to_rust(),
            subqueries=subs,
            recompile=lambda sp: replace(
                spec,
                args=tuple(
                    _resolve_rust_sp(a, sp, ra) for a, ra in zip(args, rust_args, strict=True)
                ),
                filter_expr=(
                    filter_expr._rust_for_search_path(sp) if filter_expr is not None else None
                ),
            ).to_rust(),
            pg_type=options.pg_type,
            func=spec,
            slot_binders=binders,
        )
    return Expr(spec.to_rust(), pg_type=options.pg_type, func=spec, slot_binders=binders)


def _resolve_lit_pg_type(pg_type: str | CustomType | TypeFormLike | None) -> str | None:
    if pg_type is None or isinstance(pg_type, str):
        return pg_type
    if isinstance(pg_type, CustomType):
        return validate_pg_type_name(pg_type.pg_type)
    return resolve_pg_type(pg_type, col_origin=_NoColOrigin).pg_type.removeprefix("custom:")


def make_lit_expr[T: PgValue](
    value: T, *, pg_type: str | CustomType | TypeFormLike | None = None
) -> Expr[T]:
    reject_setting_in_expr(value)
    resolved_ty = _resolve_lit_pg_type(pg_type)
    if value is None and resolved_ty is None:
        return Expr(RustExpr.null(), pg_type=None, is_null_lit=True)
    ty = resolved_ty or _infer_scalar_pg_type(value)
    return Expr(RustExpr.param(value, ty), pg_type=ty, is_null_lit=value is None)


def _infer_common_pg_type(items: Sequence[object]) -> str | None:
    for item in items:
        if (pg_ty := _expr_pg_type(item)) is not None:
            return pg_ty
    return None


def _infer_null_bind_pg_type(items: Sequence[object], resolved_ty: str | None) -> str:
    if resolved_ty is not None:
        return resolved_ty
    for item in items:
        if item is not None and not isinstance(item, (ColBase, ExprBase, ParamRefBase)):
            return _infer_scalar_pg_type(item)
    return "text"


def _to_typed_rust_arg(item: object, null_pg_type: str) -> RustExpr:
    if item is None:
        return RustExpr.param(None, null_pg_type)
    return _to_rust_arg(item)


@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, ValueExpr[R]],
    else_: UnsetType | None = UNSET,
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R | None]: ...


@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, TypedOperand[R]],
    else_: UnsetType | None = UNSET,
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R | None]: ...


@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, TypedOperand[R]],
    else_: TypedOperand[R],
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R]: ...


def case(
    *whens: tuple[BoolPredicate, ExprArg],
    else_: ExprArg | UnsetType = UNSET,
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> ExprBase:
    """Build a typed PostgreSQL `CASE WHEN cond THEN val ... [ELSE ...] END` expression (E2)."""
    if not whens:
        raise ValueError("pg.case(...) requires at least one (condition, result) tuple")
    result_vals: tuple[ExprArg, ...] = tuple(val for _, val in whens) + (
        () if isinstance(else_, UnsetType) else (else_,)
    )
    resolved_ty = _resolve_lit_pg_type(pg_type) or _infer_common_pg_type(result_vals)
    null_ty = _infer_null_bind_pg_type(result_vals, resolved_ty)
    rust_whens = [(cond._to_rust_value(), _to_typed_rust_arg(val, null_ty)) for cond, val in whens]
    rust_else = None if isinstance(else_, UnsetType) else _to_typed_rust_arg(else_, null_ty)
    return _make_expr(
        RustExpr.case(rust_whens, rust_else),
        *(item for pair in whens for item in pair),
        else_,
        pg_type=resolved_ty,
        recompile=lambda sp: RustExpr.case(
            [
                (_resolve_rust_sp(cond, sp, rc), _resolve_rust_sp(val, sp, rv))
                for (cond, val), (rc, rv) in zip(whens, rust_whens, strict=True)
            ],
            None if rust_else is None else _resolve_rust_sp(else_, sp, rust_else),
        ),
    )


def _expr_pg_type(item: object) -> str | None:
    if isinstance(item, ColBase):
        return item.pg_type
    if isinstance(item, ExprBase):
        return item._pg_type
    if isinstance(item, ParamRefBase):
        return item.pg_type
    return None


def func[R: PgValue = PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: OrderByArg = (),
    returns: type[R] | None = None,
) -> Expr[R]:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    _ = returns
    return build_func_expr(
        name,
        args,
        options=FuncCallOptions(pg_type=pg_type, agg_order_by=_normalize_order_by_arg(order_by)),
    )


def extract(field: ExtractField, source: ColBase | ExprBase | PgValue) -> Expr[Decimal]:
    """Emit a typed PostgreSQL `extract(<FIELD> FROM <source>)` expression."""
    _require_enum(field, ExtractField, param="field")
    return _unary_expr(
        lambda r: RustExpr.extract(field, r), source, _to_rust_arg(source), pg_type="numeric"
    )


def lit[T: PgValue](value: T, pg_type: str | CustomType | TypeFormLike | None = None) -> Expr[T]:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str | CustomType, *, returns: type[R]
) -> Expr[R]: ...


@overload
def cast[R: PgValue](value: ColBase | ExprBase | PgValue, pg_type: TypeForm[R]) -> Expr[R]: ...


def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue,
    pg_type: str | CustomType | TypeFormLike,
    *,
    returns: type[R] | None = None,
) -> Expr[R]:
    """Emit a typed PostgreSQL `cast(expr AS pg_type)` expression."""
    sql_ty = _resolve_cast_pg_type(pg_type, has_returns=returns is not None)
    return _unary_expr(
        lambda r: RustExpr.cast(r, sql_ty), value, _to_rust_arg(value), pg_type=sql_ty
    )


type _TupleItem[T] = Col[T] | Expr[T] | ParamRef[T]
type _TupleOperand = ColBase | ExprBase | ParamRefBase


@overload
def tuple_[T1: PgValue, T2: PgValue](
    c1: _TupleItem[T1], c2: _TupleItem[T2], /
) -> Expr[tuple[T1, T2]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue](
    c1: _TupleItem[T1], c2: _TupleItem[T2], c3: _TupleItem[T3], /
) -> Expr[tuple[T1, T2, T3]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
    c1: _TupleItem[T1],
    c2: _TupleItem[T2],
    c3: _TupleItem[T3],
    c4: _TupleItem[T4],
    /,
) -> Expr[tuple[T1, T2, T3, T4]]: ...


@overload
def tuple_(
    first: _TupleOperand, second: _TupleOperand, *rest: _TupleOperand
) -> Expr[tuple[PgValue, ...]]: ...


def tuple_(first: _TupleOperand, second: _TupleOperand, *rest: _TupleOperand) -> ExprBase:
    """Build a PostgreSQL row-value tuple `(c1, c2)` for index-backed keyset pagination."""
    items = (first, second, *rest)
    rust_items = [c._to_rust_value() for c in items]
    item_types = tuple(_expr_pg_type(c) or "text" for c in items)
    subs = _collect_subqueries(*items)
    binders = collect_slot_binders(*items)
    if subs:
        return _SubqueryCarrierExpr(
            RustExpr.tuple_(rust_items),
            subqueries=subs,
            recompile=lambda sp: RustExpr.tuple_(
                [_resolve_rust_sp(c, sp, rc) for c, rc in zip(items, rust_items, strict=True)]
            ),
            tuple_types=item_types,
            slot_binders=binders,
        )
    return Expr(RustExpr.tuple_(rust_items), tuple_types=item_types, slot_binders=binders)


def _homogenous_func_expr[R](name: str, args: tuple[ExprArg, ...]) -> Expr[R]:
    resolved_ty = _infer_common_pg_type(args)
    null_ty = _infer_null_bind_pg_type(args, resolved_ty)
    bound_args: tuple[ExprArg, ...] = tuple(
        Expr(RustExpr.param(None, null_ty), pg_type=null_ty, is_null_lit=True) if a is None else a
        for a in args
    )
    return build_func_expr(name, bound_args, options=FuncCallOptions(pg_type=resolved_ty))


def _multi_arg_func[R](name: str, first: ExprArg, rest: tuple[ExprArg, ...]) -> Expr[R]:
    if not rest:
        raise QueryBuildError(f"pg.{name}(...) requires at least two arguments")
    return _homogenous_func_expr(name, (first, *rest))


@overload
def coalesce[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...


@overload
def coalesce[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...


@overload
def coalesce[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...


def coalesce[T: PgValue](
    first: TypedOperand[T] | ValueExpr[T | None] | None,
    *rest: TypedOperand[T],
) -> Expr[T]:
    """Emit PostgreSQL `coalesce(a, b, ...)` returning the first non-null argument."""
    return _multi_arg_func("coalesce", first, rest)


@overload
def nullif(a: None, b: None) -> Expr[None]: ...


@overload
def nullif[T: PgValue](
    a: ValueExpr[T] | ValueExpr[T | None],
    b: TypedOperand[T] | ValueExpr[T | None] | None,
) -> Expr[T | None]: ...


@overload
def nullif[T: PgValue](
    a: TypedOperand[T] | ValueExpr[T | None] | None,
    b: TypedOperand[T] | ValueExpr[T | None] | None,
) -> Expr[T | None]: ...


def nullif[T: PgValue](
    a: TypedOperand[T] | ValueExpr[T | None] | None,
    b: TypedOperand[T] | ValueExpr[T | None] | None,
) -> Expr[T | None]:
    """Emit PostgreSQL `nullif(a, b)` returning `NULL` when `a = b`."""
    return _homogenous_func_expr("nullif", (a, b))


@overload
def greatest[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...


@overload
def greatest[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...


@overload
def greatest[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...


def greatest[T: PgValue](
    first: TypedOperand[T] | ValueExpr[T | None] | None,
    *rest: TypedOperand[T],
) -> Expr[T]:
    """Emit PostgreSQL `greatest(a, b, ...)`."""
    return _multi_arg_func("greatest", first, rest)


@overload
def least[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...


@overload
def least[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...


@overload
def least[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...


def least[T: PgValue](
    first: TypedOperand[T] | ValueExpr[T | None] | None,
    *rest: TypedOperand[T],
) -> Expr[T]:
    """Emit PostgreSQL `least(a, b, ...)`."""
    return _multi_arg_func("least", first, rest)
