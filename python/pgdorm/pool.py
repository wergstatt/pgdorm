"""Async PostgreSQL Pool wrapper driving the Rust `pgdorm-wire` engine."""

from __future__ import annotations

from typing import Any

from pgdorm._pgdorm import RustPool
from pgdorm.expr import Insert, Select
from pgdorm.table import Table


class Pool:
    """Async PostgreSQL 18+ connection pool backed by Rust (`pgdorm-wire`)."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_pool: RustPool, search_path: str | None = None) -> None:
        self._rust = rust_pool
        self._search_path = search_path

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | None = None,
    ) -> Pool:
        rust_pool = await RustPool.connect(dsn, max_size=max_size, search_path=search_path)
        return cls(rust_pool, search_path=search_path)

    @property
    def server_version_num(self) -> int:
        return self._rust.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._rust.is_pg19

    async def create_all(self, *tables: type[Table]) -> list[str]:
        executed: list[str] = []
        for tbl in tables:
            stmts = await self._rust.create_table(
                tbl._to_ir_spec(),
                schema_override=self._search_path,
            )
            executed.extend(stmts)
        return executed

    async def execute_raw(self, sql: str) -> None:
        await self._rust.execute_raw(sql)

    async def all[T: Table](self, query: Select[T] | Insert[T]) -> list[T]:
        if isinstance(query, Select):
            tbl = query._table
            schema = tbl.__pg_schema__ or self._search_path
            rows = await self._rust.execute_select(
                schema,
                tbl.__pg_table__,
                list(tbl.__pg_column_order__),
                query._filter._rust if query._filter is not None else None,
                [(o.column, o.descending, o.nulls_last) for o in query._order_by]
                if query._order_by
                else None,
                query._limit,
            )
            return [tbl._from_row(r) for r in rows]

        if isinstance(query, Insert):
            tbl = query._table
            inst = query._instance
            if inst is None:
                raise ValueError("Insert statement has no .values(...) attached")
            schema = tbl.__pg_schema__ or self._search_path
            cols: list[str] = []
            vals: list[Any] = []
            types: list[str] = []
            for name in tbl.__pg_column_order__:
                c = tbl.__pg_columns__[name]
                val = getattr(inst, c.slot_name)
                if val is None and (c.identity or c.default_sql is not None):
                    continue
                cols.append(c.name)
                vals.append(val)
                types.append(c.pg_type)
            returning = list(tbl.__pg_column_order__) if query._returning_all else []
            rows = await self._rust.execute_insert(
                schema,
                tbl.__pg_table__,
                cols,
                vals,
                types,
                returning,
            )
            return [tbl._from_row(r) for r in rows]

        raise TypeError(f"Unsupported query object: {type(query)!r}")

    async def one[T: Table](self, query: Select[T] | Insert[T]) -> T:
        rows = await self.all(query)
        if len(rows) != 1:
            raise LookupError(f"Expected exactly 1 row, got {len(rows)}")
        return rows[0]

    async def one_or_none[T: Table](self, query: Select[T]) -> T | None:
        rows = await self.all(query)
        if len(rows) > 1:
            raise LookupError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None
