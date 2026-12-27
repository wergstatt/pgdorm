"""Single-connection rollback isolation (`RollbackTestDB`) for fast consumer CRUD tests."""

import re
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Literal

from pgdorm.testing._root import pgd
from pgdorm.testing._template import TestDB
from pgdorm.typing import (
    Executable,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    JsonMode,
    Pool,
    Role,
    Table,
    Transaction,
)

_CONCURRENTLY_RE = re.compile(r"\bCONCURRENTLY\b", re.IGNORECASE)
_LISTEN_NOTIFY_RE = re.compile(r"\b(?:pg_notify\s*\(|LISTEN\s+|NOTIFY\s+)", re.IGNORECASE)

_CONCURRENTLY_MSG = (
    "CONCURRENTLY DDL cannot execute inside a transaction block under isolation='rollback'. "
    "Use isolation='template' or isolation='reset' for tests requiring CONCURRENTLY."
)
_LISTEN_NOTIFY_MSG = (
    "LISTEN/NOTIFY is not supported under isolation='rollback' (rolled-back transactions "
    "discard NOTIFY payloads and block concurrent listeners). "
    "Use isolation='template' or isolation='reset'."
)
_DB_DDL_MSG = (
    "CREATE/DROP DATABASE cannot execute inside a transaction block under isolation='rollback'. "
    "Use isolation='template' or isolation='reset'."
)

_MISSING = object()


class _RollbackSentinelError(Exception):
    """Internal control-flow exception forcing clean outer transaction rollback on teardown."""


def _force_rollback() -> None:
    raise _RollbackSentinelError


def _guard_sql_text(sql: str) -> None:
    if _CONCURRENTLY_RE.search(sql):
        raise RuntimeError(_CONCURRENTLY_MSG)
    if _LISTEN_NOTIFY_RE.search(sql):
        raise RuntimeError(_LISTEN_NOTIFY_MSG)


def _guard_rollback_stmt(stmt: object) -> None:
    raw_sql = getattr(stmt, "sql", None)
    if isinstance(raw_sql, str):
        _guard_sql_text(raw_sql)
        return
    try:
        compiled = pgd.compile(stmt)
    except Exception:  # noqa: BLE001 — non-compilable values are handled by the underlying tx
        return
    _guard_sql_text(compiled.sql)


class _SavepointTxProxy:
    """Nested `db.transaction()` handle backed by a savepoint inside `RollbackTestDB`."""

    __slots__ = ("_tx",)

    def __init__(self, tx: Transaction) -> None:
        self._tx = tx

    async def notify(self, channel: object, payload: object = "") -> None:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen(self, *channels: object, **_kwargs: object) -> object:
        del channels
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    async def execute(self, stmt: Executable[object]) -> int:
        _guard_rollback_stmt(stmt)
        return await self._tx.execute(stmt)

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        _guard_rollback_stmt(stmt)
        return await self._tx.all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: object = None) -> T:
        _guard_rollback_stmt(stmt)
        return await self._tx.one(stmt, error=error)  # ty: ignore[invalid-argument-type]

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        _guard_rollback_stmt(stmt)
        return await self._tx.one_or_none(stmt)

    async def scalar(self, stmt: object) -> object:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalar(stmt)

    async def scalar_or_none(self, stmt: object) -> object:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalar_or_none(stmt)

    async def scalars(self, stmt: object) -> list[object]:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalars(stmt)

    def __getattr__(self, name: str) -> object:
        return getattr(self._tx, name)


class RollbackTestDB(TestDB):
    """Single-connection `TestDB` wrapping each test in an automatically rolled-back transaction."""

    __test__ = False
    __slots__ = ("_outer_tx",)

    def __init__(
        self,
        pool: Pool,
        outer_tx: Transaction,
        schema: str | None = None,
        *,
        dsn: str | None = None,
    ) -> None:
        super().__init__(pool, schema=schema, dsn=dsn, owns_pool=False)
        self._outer_tx = outer_tx

    async def notify(self, channel: object, payload: object = "") -> None:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen(self, *channels: object, **_kwargs: object) -> object:  # ty: ignore[incompatible-method-override]
        del channels
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    async def create_database(
        self,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> str:
        del name, template, strategy
        raise RuntimeError(_DB_DDL_MSG)

    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str:
        del name, if_exists, force
        raise RuntimeError(_DB_DDL_MSG)

    async def detach_partition(
        self,
        parent: type[Table],
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str:
        if concurrently:
            raise RuntimeError(_CONCURRENTLY_MSG)
        return await self._inner_pool.detach_partition(
            parent, name, concurrently=False, finalize=finalize
        )

    async def _execute_ddl(self, ddl: object) -> None:
        _guard_rollback_stmt(ddl)
        await self._inner_pool._execute_ddl(ddl)  # ty: ignore[invalid-argument-type]

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: object = None) -> T:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one(stmt, error=error)  # ty: ignore[invalid-argument-type]

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one_or_none(stmt)

    async def scalar(self, stmt: object) -> object:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar(stmt)

    async def scalar_or_none(self, stmt: object) -> object:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar_or_none(stmt)

    async def scalars(self, stmt: object) -> list[object]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalars(stmt)

    async def exists(self, target: object, pk_value: object = _MISSING) -> bool:
        if pk_value is _MISSING:
            return await self._outer_tx.exists(target)  # ty: ignore[invalid-argument-type]
        return await self._outer_tx.exists(target, pk_value)  # ty: ignore[no-matching-overload]

    async def get(self, target: object, pk_value: object) -> object:  # ty: ignore[incompatible-method-override]
        return await self._outer_tx.get(target, pk_value)  # ty: ignore[no-matching-overload]

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json_one_or_none(stmt, mode=mode)

    def stream[T](  # ty: ignore[incompatible-method-override]
        self, stmt: Executable[T], *, batch_size: int = 1000
    ) -> AsyncIterator[list[T]]:
        _guard_rollback_stmt(stmt)
        return self._outer_tx.stream(stmt, batch_size=batch_size)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.explain(stmt, options, policy=policy)

    async def execute(self, stmt: Executable[object]) -> int:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.execute(stmt)

    async def insert(  # ty: ignore[incompatible-method-override]
        self, row: object, *, into: object = None, tag: str | None = None
    ) -> object:
        return await self._outer_tx.insert(row, into=into, tag=tag)  # ty: ignore[no-matching-overload]

    async def insert_many[T: Table](self, rows: Sequence[object]) -> list[T]:
        return await self._outer_tx.insert_many(rows)  # ty: ignore[invalid-argument-type]

    async def update(  # ty: ignore[incompatible-method-override]
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._outer_tx.update(target, patch, by=by, into=into, tag=tag)  # ty: ignore[no-matching-overload]

    async def update_versioned(  # ty: ignore[incompatible-method-override]
        self, instance: object, patch: object, *, into: object = None, tag: str | None = None
    ) -> object:
        return await self._outer_tx.update_versioned(instance, patch, into=into, tag=tag)  # ty: ignore[no-matching-overload]

    async def delete(  # ty: ignore[incompatible-method-override]
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        if pk_value is _MISSING:
            return await self._outer_tx.delete(target, into=into, tag=tag)  # ty: ignore[no-matching-overload]
        return await self._outer_tx.delete(target, pk_value, into=into, tag=tag)  # ty: ignore[no-matching-overload]

    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None:
        await self._outer_tx.delete_versioned(instance, tag=tag)

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        return await self._outer_tx.copy_in(table, rows, by_name=by_name, exclude=exclude)

    def pipeline(self) -> object:  # ty: ignore[incompatible-method-override]
        return self._outer_tx.pipeline(commit=False)

    @asynccontextmanager
    async def transaction(
        self,
        options: object = None,
        *,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> AsyncGenerator[_SavepointTxProxy]:
        del options, read_only, role
        async with self._outer_tx.savepoint():
            yield _SavepointTxProxy(self._outer_tx)


@asynccontextmanager
async def open_rollback_db(
    pool: Pool,
    *,
    schema: str | None = None,
    dsn: str | None = None,
) -> AsyncGenerator[RollbackTestDB]:
    """Open a per-test `RollbackTestDB` whose outer transaction always rolls back on exit."""
    try:
        async with pool.transaction() as outer_tx:
            yield RollbackTestDB(pool, outer_tx, schema=schema, dsn=dsn)
            _force_rollback()
    except _RollbackSentinelError:
        pass


__all__ = [
    "RollbackTestDB",
    "_SavepointTxProxy",
    "_guard_rollback_stmt",
    "open_rollback_db",
]
