from typing import overload

from pgdorm.model._expr import Expr


@overload
def and_(first: Expr[bool], /, *rest: Expr[bool] | None) -> Expr[bool]: ...


@overload
def and_(*exprs: Expr[bool] | None) -> Expr[bool] | None: ...


def and_(*exprs: Expr[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `AND`, returning `None` if all are `None`."""
    present = [e for e in exprs if e is not None]
    if not present:
        return None
    acc = present[0]
    for e in present[1:]:
        acc = acc & e
    return acc


@overload
def or_(first: Expr[bool], /, *rest: Expr[bool] | None) -> Expr[bool]: ...


@overload
def or_(*exprs: Expr[bool] | None) -> Expr[bool] | None: ...


def or_(*exprs: Expr[bool] | None) -> Expr[bool] | None:
    """Combine non-`None` boolean predicates with SQL `OR`, returning `None` if all are `None`."""
    present = [e for e in exprs if e is not None]
    if not present:
        return None
    acc = present[0]
    for e in present[1:]:
        acc = acc | e
    return acc
