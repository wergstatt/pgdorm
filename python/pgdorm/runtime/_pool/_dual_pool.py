from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Self, overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, ColBase, Create, Expr, Patch, Role, Table
from pgdorm.query import CompiledQuery, Executable, ReadQuery, Select
from pgdorm.runtime._exec import (
    _MISSING,
    ExplainOptions,
    LocalSettings,
    Pipeline,
    ReadTransaction,
    RowStream,
    ScopedPool,
    Transaction,
    TxOptions,
)
from pgdorm.runtime._pool._dual_pool_admin import _DualPoolDirectMixin
from pgdorm.runtime._pool._pool import _DEFAULT_RETRY, Pool, RetryPolicy
from pgdorm.runtime._pool._read_pool import _DEFAULT_EXPLAIN_OPTIONS, PoolConfig, ReadPool
from pgdorm.runtime._primitives import PgKeyValue
lazy from pgdorm.runtime._primitives import (
    Channel,
    ExplainPlan,
    NotifyPayload,
    PoolStats,
    TelemetryHook,
    Trace,
    trace_context,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class DualPoolStats:
    """Combined pool counter snapshot for `DualPool.stats()`."""

    tx: PoolStats
    direct: PoolStats


class DualPool(_DualPoolDirectMixin):
    """Paired transaction-pooled (`tx`) and direct (`direct`) pools for PgBouncer deployments."""

    __slots__ = ("_direct", "_tx")

    def __init__(self, tx: Pool, direct: Pool) -> None:
        if not isinstance(tx, Pool) or not isinstance(direct, Pool):
            raise TypeError(
                "Use `await pg.DualPool.connect(tx_dsn, direct_dsn)` to open a DualPool "
                "instead of passing non-Pool handles directly."
            )
        self._tx = tx
        self._direct = direct

    def __repr__(self) -> str:
        return (
            f"<DualPool tx=({self._tx._rust.debug_summary()}) "
            f"direct=({self._direct._rust.debug_summary()})>"
        )

    @classmethod
    async def connect(
        cls,
        tx_dsn: str,
        direct_dsn: str,
        *,
        tx_config: PoolConfig | None = None,
        direct_config: PoolConfig | None = None,
        search_path: str | Sequence[str] | None = None,
        telemetry: TelemetryHook | None = None,
        tx_max_size: int = 8,
        direct_max_size: int = 4,
    ) -> Self:
        tx_pool = await Pool.connect(
            tx_dsn,
            max_size=tx_max_size,
            search_path=search_path,
            pool_mode=PoolMode.TRANSACTION,
            telemetry=telemetry,
            config=tx_config,
        )
        try:
            direct_pool = await Pool.connect(
                direct_dsn,
                max_size=direct_max_size,
                search_path=search_path,
                pool_mode=PoolMode.DIRECT,
                telemetry=telemetry,
                config=direct_config,
            )
        except BaseException:
            await tx_pool.close()
            raise
        return cls(tx_pool, direct_pool)

    @property
    def tx(self) -> Pool:
        """Transaction-pooled `Pool` (`PoolMode.TRANSACTION`) for queries and transactions."""
        return self._tx

    @property
    def direct(self) -> Pool:
        """Direct `Pool` (`PoolMode.DIRECT`) for `listen()`, DDL, migrations, and session locks."""
        return self._direct

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    def drain(self) -> None:
        self._tx.drain()
        self._direct.drain()

    async def close(self) -> None:
        try:
            await self._tx.close()
        finally:
            await self._direct.close()

    def stats(self) -> DualPoolStats:
        return DualPoolStats(tx=self._tx.stats(), direct=self._direct.stats())

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._tx.set_telemetry(hook)
        self._direct.set_telemetry(hook)

    def compile(self, stmt: Executable[object]) -> CompiledQuery:
        return self._tx.compile(stmt)

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return await self._tx.one(stmt)

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._tx.one_or_none(stmt)

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._tx.all(stmt)

    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        return await self._tx.scalar(target)

    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None:
        return await self._tx.scalar_or_none(target)

    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        return await self._tx.scalars(stmt)

    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...

    async def get[T: Table](self, table: type[T] | ColBase, pk_value: object) -> T | None:
        return await self._tx._exec_get(table, pk_value)

    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...

    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...

    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...

    async def exists(
        self,
        target: Select[object] | type[Table] | ColBase,
        value: object = _MISSING,
        /,
    ) -> bool:
        return await self._tx._exec_exists(target, value, has_value=(value is not _MISSING))

    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]:
        return self._tx.stream(stmt, batch_size=batch_size)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._tx.json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        return await self._tx.json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._tx.json_one_or_none(stmt, mode=mode)

    async def execute(self, stmt: Executable[object]) -> int:
        return await self._tx.execute(stmt)

    @overload
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    @overload
    async def notify[T](self, channel: Channel[T], payload: T) -> None: ...

    async def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        await self._tx._exec_notify(channel, payload)

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
    ) -> T | OutT:
        return await self._tx._exec_insert(row, into=into, tag=tag)

    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]:
        return await self._tx.insert_many(rows)

    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...

    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...

    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> int:
        """Bulk-load rows via PostgreSQL `COPY FROM STDIN` (binary PGCOPY with text fallback)."""
        return await self._tx._exec_copy_in(table, rows, by_name=by_name, exclude=exclude)

    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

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
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    async def update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._tx._exec_update(target, patch, by=by, into=into, tag=tag)

    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T:
        return await self._tx.update_versioned(instance, patch)

    async def delete_versioned[T: Table](self, instance: T) -> None:
        await self._tx.delete_versioned(instance)

    def read_only(self) -> ReadPool:
        """Return a zero-copy `ReadPool` view sharing the transaction-pooled `tx` pool."""
        return self._tx.read_only()

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        return self._tx.as_role(role, local_settings=local_settings)

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return self._tx.pipeline()

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool = False,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.transaction(options, read_only=read_only, role=role)

    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.read_transaction(options, role=role)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: bool = False,
        role: Role | None = None,
    ) -> R:
        return await self._tx._exec_retry_transaction(
            fn, retry=retry, options=options, read_only=read_only, role=role
        )

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        return await self._tx.explain(stmt, options)

    def trace(self) -> AbstractAsyncContextManager[Trace]:
        return trace_context(self._tx._rust, self._direct._rust)
