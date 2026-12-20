"""Boolean predicate coercion and combinator helpers (`and_`, `or_`)."""

from collections.abc import Sequence
from typing import Literal, overload

from pgdorm.model._expr._expr_carrier import _binary_expr
from pgdorm.model._expr._methods import (
    Expr,
    _ExprOpsMixin,
)

type BoolPredicate = _ExprOpsMixin[bool]


def coerce_bool_predicate(pred: BoolPredicate, *, context: str) -> Expr[bool]:
    """Coerce a typed boolean `Expr[bool]` or `Col[bool]` into an `Expr[bool]`."""
    if isinstance(pred, Expr):
        return pred
    if isinstance(pred, _ExprOpsMixin):
        pg_type = pred._expr_pg_type()
        if pg_type != "bool":
            raise TypeError(
                f"{context} expects a boolean pg.Expr[bool] or pg.Col[bool], "
                f"got {type(pred).__name__} with PG type {pg_type!r}."
            )
        return Expr(pred._to_rust_value(), pg_type="bool")
    raise TypeError(
        f"{context} expects a typed pg.Expr[bool] or pg.Col[bool], got {type(pred).__name__}."
    )


def _combine_bool(
    exprs: Sequence[_ExprOpsMixin[bool] | None], op: Literal["AND", "OR"]
) -> Expr[bool] | None:
    present = [e for e in exprs if e is not None]
    if not present:
        return None
    first = present[0]
    acc: Expr[bool] = (
        first if isinstance(first, Expr) else Expr(first._to_rust_value(), pg_type="bool")
    )
    for e in present[1:]:
        acc = _binary_expr(op, acc, acc._rust, e, e._to_rust_value())
    return acc


@overload
def and_(first: _ExprOpsMixin[bool], /, *rest: _ExprOpsMixin[bool] | None) -> Expr[bool]: ...


@overload
def and_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None: ...


def and_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `AND`, returning `None` if all are `None`."""
    return _combine_bool(exprs, "AND")


@overload
def or_(first: _ExprOpsMixin[bool], /, *rest: _ExprOpsMixin[bool] | None) -> Expr[bool]: ...


@overload
def or_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None: ...


def or_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `OR`, returning `None` if all are `None`."""
    return _combine_bool(exprs, "OR")
