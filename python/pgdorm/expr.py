"""Composable PostgreSQL expression and query builders."""

from __future__ import annotations

from collections.abc import Sequence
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

    __slots__ = ("_filter", "_limit", "_order_by", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        *,
        filter: Expr | None = None,
        order_by: tuple[OrderSpec, ...] = (),
        limit: int | None = None,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._filter = filter
        self._order_by = order_by
        self._limit = limit
        self._tag = tag

    def where(self, predicate: Expr) -> Select[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Select(
            self._table,
            filter=combined,
            order_by=self._order_by,
            limit=self._limit,
            tag=self._tag,
        )

    def order_by(self, *specs: OrderSpec) -> Select[T]:
        return Select(
            self._table,
            filter=self._filter,
            order_by=(*self._order_by, *specs),
            limit=self._limit,
            tag=self._tag,
        )

    def limit(self, n: int) -> Select[T]:
        return Select(
            self._table,
            filter=self._filter,
            order_by=self._order_by,
            limit=n,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Select[T]:
        return Select(
            self._table,
            filter=self._filter,
            order_by=self._order_by,
            limit=self._limit,
            tag=op_name,
        )


class Insert[T: "Table"]:
    """Immutable single-row `INSERT ... RETURNING` builder targeting a `pg.Table`."""

    __slots__ = ("_instance", "_returning_all", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        instance: T | None = None,
        *,
        returning_all: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._instance = instance
        self._returning_all = returning_all
        self._tag = tag

    def values(self, instance: T) -> Insert[T]:
        return Insert(
            self._table,
            instance,
            returning_all=self._returning_all,
            tag=self._tag,
        )

    def returning(self, target: type[T]) -> Insert[T]:
        if target is not self._table:
            raise TypeError(f"Expected returning({self._table.__name__}), got {target!r}")
        return Insert(self._table, self._instance, returning_all=True, tag=self._tag)

    def tag(self, op_name: str) -> Insert[T]:
        return Insert(
            self._table,
            self._instance,
            returning_all=self._returning_all,
            tag=op_name,
        )


class InsertMany[T: "Table"]:
    """Bulk `INSERT ... SELECT FROM unnest(...) WITH ORDINALITY` builder (1 `queryid` forever)."""

    __slots__ = ("_instances", "_returning_all", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        instances: Sequence[T],
        *,
        returning_all: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._instances = tuple(instances)
        self._returning_all = returning_all
        self._tag = tag

    def returning(self, target: type[T]) -> InsertMany[T]:
        if target is not self._table:
            raise TypeError(f"Expected returning({self._table.__name__}), got {target!r}")
        return InsertMany(self._table, self._instances, returning_all=True, tag=self._tag)

    def tag(self, op_name: str) -> InsertMany[T]:
        return InsertMany(
            self._table,
            self._instances,
            returning_all=self._returning_all,
            tag=op_name,
        )


class Update[T: "Table"]:
    """Immutable `UPDATE ... SET ... WHERE ... RETURNING` builder."""

    __slots__ = ("_filter", "_returning_all", "_sets", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        *,
        sets: tuple[tuple[str, Any], ...] = (),
        filter: Expr | None = None,
        returning_all: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._sets = sets
        self._filter = filter
        self._returning_all = returning_all
        self._tag = tag

    def set(self, **values: Any) -> Update[T]:
        merged = dict(self._sets)
        merged.update(values)
        # Canonical schema-ordinal ordering keeps `pg_stat_statements` deterministic!
        ordered = tuple(
            (name, merged[name]) for name in self._table.__pg_column_order__ if name in merged
        )
        unknown = set(merged) - set(self._table.__pg_columns__)
        if unknown:
            raise AttributeError(f"Unknown columns on {self._table.__name__}: {sorted(unknown)}")
        return Update(
            self._table,
            sets=ordered,
            filter=self._filter,
            returning_all=self._returning_all,
            tag=self._tag,
        )

    def where(self, predicate: Expr) -> Update[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Update(
            self._table,
            sets=self._sets,
            filter=combined,
            returning_all=self._returning_all,
            tag=self._tag,
        )

    def returning(self, target: type[T]) -> Update[T]:
        if target is not self._table:
            raise TypeError(f"Expected returning({self._table.__name__}), got {target!r}")
        return Update(
            self._table,
            sets=self._sets,
            filter=self._filter,
            returning_all=True,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Update[T]:
        return Update(
            self._table,
            sets=self._sets,
            filter=self._filter,
            returning_all=self._returning_all,
            tag=op_name,
        )


class Delete[T: "Table"]:
    """Immutable `DELETE FROM ... WHERE ... RETURNING` builder."""

    __slots__ = ("_filter", "_returning_all", "_table", "_tag")

    def __init__(
        self,
        table: type[T],
        *,
        filter: Expr | None = None,
        returning_all: bool = False,
        tag: str | None = None,
    ) -> None:
        self._table = table
        self._filter = filter
        self._returning_all = returning_all
        self._tag = tag

    def where(self, predicate: Expr) -> Delete[T]:
        combined = predicate if self._filter is None else (self._filter & predicate)
        return Delete(
            self._table,
            filter=combined,
            returning_all=self._returning_all,
            tag=self._tag,
        )

    def returning(self, target: type[T]) -> Delete[T]:
        if target is not self._table:
            raise TypeError(f"Expected returning({self._table.__name__}), got {target!r}")
        return Delete(
            self._table,
            filter=self._filter,
            returning_all=True,
            tag=self._tag,
        )

    def tag(self, op_name: str) -> Delete[T]:
        return Delete(
            self._table,
            filter=self._filter,
            returning_all=self._returning_all,
            tag=op_name,
        )


type Statement[T: "Table"] = Select[T] | Insert[T] | InsertMany[T] | Update[T] | Delete[T]


def select[T: "Table"](table: type[T]) -> Select[T]:
    return Select(table)


def insert[T: "Table"](table: type[T]) -> Insert[T]:
    return Insert(table)


def insert_many[T: "Table"](table: type[T], instances: Sequence[T]) -> InsertMany[T]:
    return InsertMany(table, instances)


def update[T: "Table"](table: type[T]) -> Update[T]:
    return Update(table)


def delete[T: "Table"](table: type[T]) -> Delete[T]:
    return Delete(table)
