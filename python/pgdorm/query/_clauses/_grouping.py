"""Typed GROUP BY grouping sets (`rollup`, `cube`, `grouping_sets`, `grouping`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.enums import GroupByKind
from pgdorm.model import Expr, ExprBase, FuncNode, QueryBuildError


def _as_expr_item(item: object, *, label: str) -> ExprBase:
    if isinstance(item, ExprBase):
        return item
    raise QueryBuildError(
        f"{label} expects column or expression arguments, got {type(item).__name__}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupByItem:
    """Single item in a `GROUP BY` clause (`expr`, `ROLLUP`, `CUBE`, `GROUPING SETS`)."""

    kind: Literal[GroupByKind.ROLLUP, GroupByKind.CUBE, GroupByKind.GROUPING_SETS]
    exprs: tuple[ExprBase, ...] = ()
    sets: tuple[tuple[ExprBase, ...], ...] = ()


type GroupBySpec = GroupByItem | ExprBase


def rollup(*cols: ExprBase) -> GroupByItem:
    """Construct a `ROLLUP(col1, col2, ...)` grouping item."""
    if not cols:
        raise QueryBuildError("rollup() requires at least one column or expression")
    return GroupByItem(
        kind=GroupByKind.ROLLUP,
        exprs=tuple(_as_expr_item(c, label="rollup()") for c in cols),
    )


def cube(*cols: ExprBase) -> GroupByItem:
    """Construct a `CUBE(col1, col2, ...)` grouping item."""
    if not cols:
        raise QueryBuildError("cube() requires at least one column or expression")
    return GroupByItem(
        kind=GroupByKind.CUBE,
        exprs=tuple(_as_expr_item(c, label="cube()") for c in cols),
    )


def grouping_sets(*sets: Sequence[ExprBase] | ExprBase) -> GroupByItem:
    """Construct a `GROUPING SETS((...), (...))` grouping item."""
    if not sets:
        raise QueryBuildError("grouping_sets() requires at least one grouping set")
    normalized: list[tuple[ExprBase, ...]] = []
    for item in sets:
        if isinstance(item, ExprBase):
            normalized.append((item,))
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            normalized.append(tuple(_as_expr_item(c, label="grouping_sets()") for c in item))
        else:
            raise QueryBuildError(
                "grouping_sets() expects sequences of columns/expressions, "
                f"got {type(item).__name__}"
            )
    return GroupByItem(kind=GroupByKind.GROUPING_SETS, sets=tuple(normalized))


def grouping(*cols: ExprBase) -> Expr[int]:
    """Construct a SQL `grouping(col1, ...)` bitmask expression."""
    if not cols:
        raise QueryBuildError("grouping() requires at least one column or expression")
    nodes = tuple(_as_expr_item(c, label="grouping()").node for c in cols)
    return Expr(FuncNode(name="grouping", args=nodes), pg_type="int4")
