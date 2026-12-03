"""Stateless scalar expression helpers shared by `model/` DDL hooks and `query/`."""

from collections.abc import Sequence
from decimal import Decimal
from typing import assert_never, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import ExtractField, _require_enum
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._expr import Expr, ExprArg, ExprBase
from pgdorm.model._expr_ops import OrderSpec, TypedOperand, ValueExpr
from pgdorm.model._fts_json import make_func_expr, make_lit_expr
from pgdorm.model._types import PgValue, QueryBuildError


def _col_or_expr_to_rust(item: ColBase | ExprBase) -> RustExpr:
    match item:
        case ColBase():
            return item._rust_col()
        case ExprBase():
            return item._rust
        case _:
            assert_never(item)


def _expr_pg_type(item: object) -> str | None:
    if isinstance(item, ColBase):
        return item.pg_type
    if isinstance(item, ExprBase):
        return item._pg_type
    return None


@overload
def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: type[R],
) -> Expr[R]: ...


@overload
def func(
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: None = None,
) -> Expr[PgValue]: ...


def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: type[R] | None = None,
) -> Expr[R] | Expr[PgValue]:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    _ = returns
    return make_func_expr(name, args, pg_type=pg_type, agg_order_by=order_by)


def extract(field: ExtractField, source: ColBase | ExprBase | PgValue) -> Expr[Decimal]:
    """Emit a typed PostgreSQL `EXTRACT(<FIELD> FROM <source>)` expression."""
    _require_enum(field, ExtractField, param="field")
    src_rust = (
        source._rust_col()
        if isinstance(source, ColBase)
        else (source._rust if isinstance(source, ExprBase) else make_lit_expr(source)._rust)
    )
    return Expr(RustExpr.extract(field, src_rust), pg_type="numeric")


def lit[T: PgValue](value: T, pg_type: str | None = None) -> Expr[T]:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: type[R]
) -> Expr[R]: ...


@overload
def cast(
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: None = None
) -> Expr[PgValue]: ...


def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: type[R] | None = None
) -> Expr[R] | Expr[PgValue]:
    """Emit a typed PostgreSQL `CAST(expr AS pg_type)` expression."""
    match value:
        case ColBase():
            return value.cast(pg_type) if returns is None else value.cast(pg_type, returns=returns)
        case ExprBase():
            return value.cast(pg_type) if returns is None else value.cast(pg_type, returns=returns)
        case _:
            lit_expr = make_lit_expr(value)
            return (
                lit_expr.cast(pg_type)
                if returns is None
                else lit_expr.cast(pg_type, returns=returns)
            )


@overload
def tuple_[T1: PgValue, T2: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], /
) -> Expr[tuple[T1, T2]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], c3: Col[T3] | Expr[T3], /
) -> Expr[tuple[T1, T2, T3]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
    c1: Col[T1] | Expr[T1],
    c2: Col[T2] | Expr[T2],
    c3: Col[T3] | Expr[T3],
    c4: Col[T4] | Expr[T4],
    /,
) -> Expr[tuple[T1, T2, T3, T4]]: ...


@overload
def tuple_(
    first: ColBase | ExprBase, second: ColBase | ExprBase, *rest: ColBase | ExprBase
) -> Expr[tuple[PgValue, ...]]: ...


def tuple_(
    first: ColBase | ExprBase, second: ColBase | ExprBase, *rest: ColBase | ExprBase
) -> ExprBase:
    """Build a PostgreSQL row-value tuple `(c1, c2)` for index-backed keyset pagination."""
    items = (first, second, *rest)
    rust_items = [_col_or_expr_to_rust(c) for c in items]
    item_types = tuple(
        (c.pg_type if isinstance(c, ColBase) else (c._pg_type or "text")) for c in items
    )
    return Expr(RustExpr.tuple_(rust_items), tuple_types=item_types)


def coalesce[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T], *rest: TypedOperand[T]
) -> Expr[T]:
    """Emit PostgreSQL `COALESCE(a, b, ...)` returning the first non-null argument."""
    if not rest:
        raise QueryBuildError("pg.coalesce(...) requires at least two arguments")
    return make_func_expr("COALESCE", (first, *rest), pg_type=_expr_pg_type(first))


def nullif[T: PgValue](a: ValueExpr[T] | ValueExpr[T | None], b: TypedOperand[T]) -> Expr[T | None]:
    """Emit PostgreSQL `NULLIF(a, b)` returning `NULL` when `a = b`."""
    return make_func_expr("NULLIF", (a, b), pg_type=_expr_pg_type(a))


def greatest[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]:
    """Emit PostgreSQL `GREATEST(a, b, ...)`."""
    if not rest:
        raise QueryBuildError("pg.greatest(...) requires at least two arguments")
    return make_func_expr("GREATEST", (first, *rest), pg_type=_expr_pg_type(first))


def least[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]:
    """Emit PostgreSQL `LEAST(a, b, ...)`."""
    if not rest:
        raise QueryBuildError("pg.least(...) requires at least two arguments")
    return make_func_expr("LEAST", (first, *rest), pg_type=_expr_pg_type(first))
