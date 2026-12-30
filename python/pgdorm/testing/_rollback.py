"""Single-connection rollback isolation (`RollbackTestDB`) for fast consumer CRUD tests."""

import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Literal, Never, Protocol, runtime_checkable

from pgdorm.testing._root import pgd
from pgdorm.testing._template import TestDB
from pgdorm.typing import (
    Channel,
    Executable,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    Expr,
    JsonMode,
    LocalSettings,
    Pipeline,
    Pool,
    Role,
    Table,
    Transaction,
    TxOptions,
)

type _MissingErr = type[BaseException] | Callable[[], BaseException] | None
type _PartitionBounds = pgd.PartitionBounds
_MISSING = object()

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
        tx._stmt_guard = _guard_rollback_stmt
        self._tx = tx

    async def notify(self, channel: Channel[object], payload: object = "") -> Never:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen(self, *channels: Channel[object], **_kwargs: object) -> Never:
        del channels
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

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
    _atomic_single_dml: bool = False

    def __init__(
        self,
        pool: Pool,
        outer_tx: Transaction,
        schema: str | None = None,
        *,
        dsn: str = "",
    ) -> None:
        super().__init__(pool, schema=schema, dsn=dsn, owns_pool=False)
        outer_tx._stmt_guard = _guard_rollback_stmt
        self._outer_tx = outer_tx

    def _before_write(self) -> None:
        self._outer_tx._require_open()

    async def _exec_all[T](self, stmt: Executable[T]) -> list[T]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.all(stmt)

    async def _exec_one[T](self, stmt: Executable[T], *, error: _MissingErr = None) -> T:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one(stmt, error=error)

    async def _exec_one_or_none[T](self, stmt: Executable[T]) -> T | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.one_or_none(stmt)

    async def _exec_scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar(stmt)

    async def _exec_scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalar_or_none(stmt)

    async def _exec_scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.scalars(stmt)

    async def _get_impl(self, target: object, pk_value: object) -> object:
        return await self._outer_tx._get_impl(target, pk_value)

    async def _exists_impl(self, target: object, value: object = _MISSING) -> bool:
        if value is _MISSING:
            return await self._outer_tx._exists_impl(target)
        return await self._outer_tx._exists_impl(target, value)

    async def _exec_json(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json(stmt, mode=mode)

    async def _exec_json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json_one(stmt, mode=mode)

    async def _exec_json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.json_one_or_none(stmt, mode=mode)

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx._exec_explain(stmt, options, policy=policy)

    async def execute(self, stmt: Executable[object]) -> int:
        _guard_rollback_stmt(stmt)
        return await self._outer_tx.execute(stmt)

    async def notify(self, channel: Channel[object], payload: object = "") -> Never:
        del channel, payload
        raise RuntimeError(_LISTEN_NOTIFY_MSG)

    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: Channel[P],
        auto_reconnect: bool = False,
    ) -> Never:
        del channel, extra_channels, auto_reconnect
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

    async def create_all(self, *targets: object, lock_timeout: str | None = "2s") -> Never:
        del targets, lock_timeout
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def drop_all(
        self, *targets: object, cascade: bool = False, lock_timeout: str | None = "2s"
    ) -> Never:
        del targets, cascade, lock_timeout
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
        lock_timeout: str | None = "2s",
    ) -> str:
        del lock_timeout
        return await self._outer_tx.attach_partition(parent, partition, bounds=bounds)

    async def detach_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
        lock_timeout: str | None = "2s",
    ) -> Never:
        del parent, name, finalize, lock_timeout
        if concurrently:
            raise RuntimeError(_CONCURRENTLY_MSG)
        raise RuntimeError(_SEPARATE_CONN_MSG)

    async def drop_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = True,
        if_exists: bool = False,
        lock_timeout: str | None = "2s",
    ) -> Never:
        del parent, name, if_exists, lock_timeout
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

    # typing-boundary: Transaction.stream returns AsyncIterator while Pool.stream returns RowStream
    def stream[T](  # ty: ignore[incompatible-method-override]
        self, stmt: Executable[T], *, batch_size: int = 1000
    ) -> AsyncIterator[list[T]]:
        _guard_rollback_stmt(stmt)
        return self._outer_tx.stream(stmt, batch_size=batch_size)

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
