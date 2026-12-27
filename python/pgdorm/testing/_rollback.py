"""Single-connection rollback isolation (`RollbackTestDB`) for fast consumer CRUD tests."""

import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Never, Protocol, overload, runtime_checkable
from uuid import UUID

from pgdorm.testing._root import pgd
from pgdorm.testing._template import TestDB
from pgdorm.typing import (
    BoundCol,
    Channel,
    Col,
    Create,
    Executable,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    Expr,
    JsonMode,
    LocalSettings,
    Patch,
    Pipeline,
    Pool,
    Role,
    Select,
    Table,
    Transaction,
    TxOptions,
)

type _KeyVal = int | str | UUID | date | datetime | Decimal | bytes
type _MissingErr = type[BaseException] | Callable[[], BaseException] | None
type _PartitionBounds = pgd.PartitionBounds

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
_TX_OPTIONS_MSG = (
    "Transaction options (options, read_only=True, role) cannot be applied inside a savepoint "
    "under isolation='rollback'. Use isolation='template' or isolation='reset'."
)
_SEPARATE_CONN_MSG = (
    "read_only(), as_role(), read_transaction(), retry_transaction(), create_all(), drop_all(), "
    "create_schema(), drop_schema(), detach_partition(), and simulate_scale() require a separate "
    "connection or top-level transaction incompatible with isolation='rollback'. "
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


@runtime_checkable
class _HasSqlText(Protocol):
    sql: object


def _guard_rollback_stmt(stmt: object) -> None:
    if isinstance(stmt, _HasSqlText) and isinstance(stmt.sql, str):
        _guard_sql_text(stmt.sql)
        return
    try:
        compiled = pgd.compile(stmt)
    except Exception:  # noqa: BLE001 — non-compilable values are handled by the underlying tx
        return
    _guard_sql_text(compiled.sql)


async def _run_tx_ddl(tx: Transaction, ddl: object) -> None:
    _guard_rollback_stmt(ddl)
    # typing-boundary: forwards CompiledDdl without exposing internal DDL type in pgdorm.typing
    await tx._execute_ddl(ddl)  # ty: ignore[invalid-argument-type]


class _SavepointTxProxy:
    """Nested `db.transaction()` handle backed by a savepoint inside `RollbackTestDB`."""

    __slots__ = ("_tx",)

    def __init__(self, tx: Transaction) -> None:
        self._tx = tx

    async def notify(self, channel: str | Channel[object], payload: object = "") -> Never:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen(self, *channels: object, **_kwargs: object) -> Never:
        del channels
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    async def execute(self, stmt: Executable[object]) -> int:
        _guard_rollback_stmt(stmt)
        return await self._tx.execute(stmt)

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        _guard_rollback_stmt(stmt)
        return await self._tx.all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: _MissingErr = None) -> T:
        _guard_rollback_stmt(stmt)
        return await self._tx.one(stmt, error=error)

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        _guard_rollback_stmt(stmt)
        return await self._tx.one_or_none(stmt)

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalar(stmt)

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalar_or_none(stmt)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        _guard_rollback_stmt(stmt)
        return await self._tx.scalars(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._tx.json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._tx.json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        _guard_rollback_stmt(stmt)
        return await self._tx.json_one_or_none(stmt, mode=mode)

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]:
        _guard_rollback_stmt(stmt)
        return self._tx.stream(stmt, batch_size=batch_size)

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        _guard_rollback_stmt(stmt)
        return await self._tx._exec_explain(stmt, options, policy=policy)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        _guard_rollback_stmt(stmt)
        return await self._tx.explain(stmt, options, policy=policy)

    def pipeline(self, *, commit: bool = False) -> Pipeline:
        del commit
        return self._tx.pipeline(commit=False)

    async def _execute_ddl(self, ddl: object) -> None:
        await _run_tx_ddl(self._tx, ddl)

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
        dsn: str = "",
    ) -> None:
        super().__init__(pool, schema=schema, dsn=dsn, owns_pool=False)
        self._outer_tx = outer_tx

    async def notify(self, channel: str | Channel[object], payload: object = "") -> Never:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen(
        self,
        channel: str | Channel[object],
        *extra_channels: str,
        into: type[object] | None = None,
        auto_reconnect: bool = False,
    ) -> Never:
        del channel, extra_channels, into, auto_reconnect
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

    async def create_all(self, *targets: object) -> Never:
        del targets
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def drop_all(self, *targets: object, cascade: bool = False) -> Never:
        del targets, cascade
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> Never:
        del name, if_not_exists
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> Never:
        del name, if_exists, cascade
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def simulate_scale(self, table: type[Table], *, relpages: int, reltuples: float) -> Never:
        del table, relpages, reltuples
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: _PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        sqls = await self._outer_tx.create_partitions(
            parent, [(name, bounds)], if_not_exists=if_not_exists
        )
        return sqls[0]

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, _PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        return await self._outer_tx.create_partitions(parent, specs, if_not_exists=if_not_exists)

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: _PartitionBounds,
    ) -> str:
        return await self._outer_tx.attach_partition(parent, partition, bounds=bounds)

    async def detach_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> Never:
        del parent, name, finalize
        if concurrently:
            raise RuntimeError(_CONCURRENTLY_MSG)
        raise RuntimeError(_SEPARATE_CONN_MSG)

    def read_only(self) -> Never:
        raise RuntimeError(_SEPARATE_CONN_MSG)

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> Never:
        del role, local_settings
        raise RuntimeError(_SEPARATE_CONN_MSG)

    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> Never:
        del options, role
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def retry_transaction(self, *args: object, **kwargs: object) -> Never:
        del args, kwargs
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def _execute_ddl(self, ddl: object) -> None:
        await _run_tx_ddl(self._outer_tx, ddl)

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: _MissingErr = None) -> T:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one(stmt, error=error)

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one_or_none(stmt)

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar(stmt)

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar_or_none(stmt)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalars(stmt)

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: _KeyVal) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, pk_value: object = _MISSING) -> bool:
        if pk_value is _MISSING:
            return await self._outer_tx._exists_impl(target)
        return await self._outer_tx._exists_impl(target, pk_value)

    @overload
    async def get[T: Table](self, target: type[T], pk_value: _KeyVal) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        return await self._outer_tx._get_impl(target, pk_value)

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

    # typing-boundary: Transaction.stream returns AsyncIterator while Pool.stream returns RowStream
    def stream[T](  # ty: ignore[incompatible-method-override]
        self, stmt: Executable[T], *, batch_size: int = 1000
    ) -> AsyncIterator[list[T]]:
        _guard_rollback_stmt(stmt)
        return self._outer_tx.stream(stmt, batch_size=batch_size)

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx._exec_explain(stmt, options, policy=policy)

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

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def insert[T: Table](
        self, row: Sequence[T | Create[T]], *, into: None = None, tag: str | None = None
    ) -> list[T]: ...

    @overload
    async def insert[T: Table, Out](
        self, row: Sequence[T | Create[T]], *, into: type[Out], tag: str | None = None
    ) -> list[Out]: ...

    async def insert(
        self,
        row: object,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._outer_tx._insert_impl(row, into=into, tag=tag)

    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]:
        return await self._outer_tx.insert_many(rows)

    @overload
    async def update[T: Table](
        self,
        target: T | _KeyVal,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, Out](
        self,
        target: T | _KeyVal,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: BoundCol[Table, object] | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._outer_tx._update_impl(target, patch, by=by, into=into, tag=tag)

    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    async def update_versioned(
        self,
        instance: Table,
        patch: Patch[Table],
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._outer_tx.update_versioned(instance, patch, into=into, tag=tag)

    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...

    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: _KeyVal,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[Out](
        self,
        target: type[Table],
        pk_value: _KeyVal,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def delete[T: Table, V](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[T: Table, V, Out](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def delete(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        if pk_value is _MISSING:
            return await self._outer_tx._delete_impl(target, into=into, tag=tag)
        return await self._outer_tx._delete_impl(target, pk_value, into=into, tag=tag)

    async def delete_versioned(self, instance: Table, *, tag: str | None = None) -> None:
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

    def pipeline(self) -> Pipeline:
        return self._outer_tx.pipeline(commit=False)

    @asynccontextmanager
    async def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> AsyncGenerator[_SavepointTxProxy]:
        if options is not None or read_only is True or role is not None:
            raise RuntimeError(_TX_OPTIONS_MSG)
        async with self._outer_tx.savepoint():
            yield _SavepointTxProxy(self._outer_tx)


@asynccontextmanager
async def open_rollback_db(
    pool: Pool,
    *,
    schema: str | None = None,
    dsn: str = "",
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
