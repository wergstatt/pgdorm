"""Composable PostgreSQL expression and query builders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pgdorm._pgdorm import RustExpr

if TYPE_CHECKING:
    from pgdorm.table import Col, Table


@dataclass(frozen=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False


class Expr:
    """Immutable PostgreSQL expression backed by Rust's `pgdorm_compiler::Expr`."""

    __slots__ = ("_rust",)

    def __init__(self, rust_expr: RustExpr) -> None:
        self._rust = rust_expr

    def __and__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "AND", other._rust))

    def __or__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "OR", other._rust))

    def __invert__(self) -> Expr:
        return Expr(RustExpr.not_(self._rust))


def _coerce_rhs(col: Col[Any], other: Any) -> RustExpr:
    from pgdorm.table import Col as ColCls

    if isinstance(other, ColCls):
        return RustExpr.column(other.name)
    if isinstance(other, Expr):
        return other._rust
    return RustExpr.param(other, col.pg_type)


class Select[T: "Table"]:
    """Immutable, generative `SELECT` query targeting a `pg.Table`."""

    __slots__ = ("_filter", "_limit", "_order_by", "_table")

    def __init__(
        self,
        table: type[T],
        *,
        filter: Expr | None = None,
        order_by: tuple[OrderSpec, ...] = (),
        limit: int | None = None,
    ) -> None:
        self._table = table
        self._filter = filter
        self._order_by = order_by
        self._limit = limit

    def where(self, predicate: Expr) -> Select[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Select(
            self._table,
            filter=combined,
            order_by=self._order_by,
            limit=self._limit,
        )

    def order_by(self, *specs: OrderSpec) -> Select[T]:
        return Select(
            self._table,
            filter=self._filter,
            order_by=(*self._order_by, *specs),
            limit=self._limit,
        )

    def limit(self, n: int) -> Select[T]:
        return Select(
            self._table,
            filter=self._filter,
            order_by=self._order_by,
            limit=n,
        )


class Insert[T: "Table"]:
    """Immutable `INSERT ... RETURNING` builder targeting a `pg.Table`."""

    __slots__ = ("_instance", "_returning_all", "_table")

    def __init__(
        self,
        table: type[T],
        instance: T | None = None,
        *,
        returning_all: bool = False,
    ) -> None:
        self._table = table
        self._instance = instance
        self._returning_all = returning_all

    def values(self, instance: T) -> Insert[T]:
        return Insert(self._table, instance, returning_all=self._returning_all)

    def returning(self, target: type[T]) -> Insert[T]:
        if target is not self._table:
            raise TypeError(f"Expected returning({self._table.__name__}), got {target!r}")
        return Insert(self._table, self._instance, returning_all=True)


def select[T: "Table"](table: type[T]) -> Select[T]:
    return Select(table)


def insert[T: "Table"](table: type[T]) -> Insert[T]:
    return Insert(table)
