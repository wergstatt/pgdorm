import asyncio
import random
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import ClassVar, Literal, Self, cast, overload

from pgdorm._pgdorm import RetryablePgError, RustCompiledDdl
from pgdorm.enums import IsolationLevel, OnCommit, PoolMode
from pgdorm.model import (
    Expr,
    PartitionBounds,
    RegistryItem,
    Role,
    SchemaLintError,
    Table,
    validate_schema_set,
)
from pgdorm.query import (
    Executable,
    compile_attach_partition,
    compile_create_partition,
    func,
    lit,
    select_expr,
)
from pgdorm.query import cast as sql_cast
from pgdorm.runtime._executors import _WriteExecutor, validate_retry_args
from pgdorm.runtime._extensions import (
    build_create_all_batch,
    drop_all_tables,
    execute_create_all_batch,
    extract_registry_extensions,
    unpack_schema_targets,
)
from pgdorm.runtime._partitions import execute_detach_partition
from pgdorm.runtime._pipeline import Pipeline
from pgdorm.runtime._rbac_bootstrap import (
    extract_registry_roles,
    needs_rbac_bootstrap,
    prepare_rbac_bootstrap_ddls,
)
from pgdorm.runtime._read_pool import PoolConfig, ReadPool
from pgdorm.runtime._scoped import ScopedPool
from pgdorm.runtime._shortcuts import compile_create_partitions_batch
from pgdorm.runtime._trace import ExplainPlan, PoolStats, TelemetryHook
from pgdorm.runtime._tx import (
    LocalSettings,
    ReadTransaction,
    Transaction,
    _PipelineContext,
    _TxContext,
    prepare_tx_settings,
)
lazy from pgdorm.runtime._listen import Listener, build_payload_decoder


@dataclass(frozen=True, kw_only=True, slots=True)
class RetryPolicy:
    """Retry and exponential-backoff configuration for `Pool.retry_transaction(...)`."""

    max_attempts: int = 3
    base_delay: float = 0.05
    max_delay: float = 1.0

    def __post_init__(self) -> None:
        validate_retry_args(self.max_attempts, self.base_delay, self.max_delay)


_DEFAULT_RETRY = RetryPolicy()


@dataclass(frozen=True, kw_only=True, slots=True)
class DualPoolStats:
    """Combined pool counter snapshot for `DualPool.stats()`."""

    tx: PoolStats
    direct: PoolStats


class Pool(_WriteExecutor, ReadPool):
    """Read-write connection pool; call `pool.read_only()` to obtain a narrowed `ReadPool` view."""

    __slots__ = ()
    _read_only_wrap: ClassVar[bool] = False

    def read_only(self) -> ReadPool:
        """Return a zero-copy `ReadPool` view sharing this pool without closing it on exit."""
        return ReadPool(
            self._rust, search_path=self._search_path, pool_mode=self._pool_mode, owns_pool=False
        )

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        """Return a zero-cost, PgBouncer-safe read-write pool view scoped to `role`."""
        return ScopedPool(
            self._rust,
            role,
            local_settings=local_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    async def create_database(self, name: str, *, template: str | None = None) -> None:
        await self._rust.execute_ddl(RustCompiledDdl.create_database(name, template=template))

    async def drop_database(
        self, name: str, *, if_exists: bool = True, force: bool = False
    ) -> None:
        await self._rust.execute_ddl(
            RustCompiledDdl.drop_database(name, if_exists=if_exists, force=force)
        )

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> None:
        await self._rust.execute_ddl(
            RustCompiledDdl.create_schema(name, if_not_exists=if_not_exists)
        )

    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> None:
        await self._rust.execute_ddl(
            RustCompiledDdl.drop_schema(name, if_exists=if_exists, cascade=cascade)
        )

    async def drop_all(self, *tables: RegistryItem, cascade: bool = False) -> list[str]:
        phys = unpack_schema_targets(tables, method_name="drop_all")
        validate_schema_set(phys)
        async with self.transaction() as tx:
            return await drop_all_tables(
                tx,
                phys,
                search_path=self._search_path,
                cascade=cascade,
            )

    async def _deallocate_all(self) -> None:
        await self._rust.execute_ddl(RustCompiledDdl.deallocate_all())

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._rust._debug_leave_conn_in_tx()

    async def create_all(self, *tables: RegistryItem) -> list[str]:
        phys = unpack_schema_targets(tables, method_name="create_all")
        roles = extract_registry_roles(tables)
        extensions = extract_registry_extensions(tables)
        validate_schema_set(phys, roles=roles)
        if self._pool_mode is PoolMode.TRANSACTION and (
            bad := next((t for t in phys if t.__pg_temp_mode__ is OnCommit.DELETE_ROWS), None)
        ):
            raise SchemaLintError(
                f"{bad.__name__} uses on_commit=OnCommit.DELETE_ROWS, which is "
                "incompatible with pool_mode=PoolMode.TRANSACTION; use "
                "on_commit=OnCommit.DROP instead."
            )
        batch = build_create_all_batch(phys, search_path=self._search_path, extensions=extensions)
        if needs_rbac_bootstrap(phys, roles):
            rbac_ddls = await prepare_rbac_bootstrap_ddls(
                self._rust,
                phys,
                roles,
                search_path=self._search_path,
            )
            for ddl in rbac_ddls:
                batch.add(ddl)
        async with self.transaction() as tx:
            return await execute_create_all_batch(tx, batch)

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        """Inject synthetic planner statistics via `pg_restore_relation_stats`."""
        explicit_schema = table.__pg_schema__ or (
            self._search_path.split(",", 1)[0].strip() if self._search_path else None
        )
        schema_arg = lit(explicit_schema) if explicit_schema else func("current_schema")
        stmt = select_expr(
            func(
                "pg_restore_relation_stats",
                lit("schemaname"),
                schema_arg,
                lit("relname"),
                lit(table.__pg_table__),
                lit("relpages"),
                sql_cast(lit(int(relpages)), "int4"),
                lit("reltuples"),
                sql_cast(lit(float(reltuples)), "float4"),
            )
        )
        await self._rust.execute_compiled(self._compile(stmt))

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        ddl = compile_create_partition(
            parent,
            name=name,
            bounds=bounds,
            if_not_exists=if_not_exists,
            search_path=self._search_path,
        )
        await self._rust.execute_ddl(ddl)
        return ddl.sql

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = False,
    ) -> list[str]:
        """Create multiple partitions of `parent` in a single 1-RTT transaction pipeline."""
        if not specs:
            return []
        queries, sqls = compile_create_partitions_batch(
            parent, specs, if_not_exists=if_not_exists, search_path=self._search_path
        )
        async with self.transaction() as tx:
            await tx._rust.execute_pipeline(queries, commit=True)
            tx._committed = True
        return sqls

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        """Attach an existing table as a partition of `parent`."""
        ddl = compile_attach_partition(
            parent,
            partition,
            bounds=bounds,
            search_path=self._search_path,
        )
        await self._rust.execute_ddl(ddl)
        return ddl.sql

    async def detach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        concurrently: bool = True,
        finalize: bool = False,
    ) -> str:
        """Detach `partition` from `parent`, auto-resuming `FINALIZE` when `inhdetachpending`."""
        return await execute_detach_partition(
            self,
            parent,
            partition,
            concurrently=concurrently,
            finalize=finalize,
            search_path=self._search_path,
        )

    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[str]]: ...

    @overload
    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T],
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...

    @asynccontextmanager
    async def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T] | None = None,
        auto_reconnect: bool = False,
    ) -> AsyncGenerator[Listener[T | str]]:
        decoder = build_payload_decoder(into)
        rust_listener = await self._rust.listen(
            [channel, *extra_channels], auto_reconnect=auto_reconnect
        )
        listener = Listener(rust_listener, decoder=decoder)
        try:
            yield listener
        finally:
            await listener.close()

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return _PipelineContext(
            Pipeline(self._rust, search_path=self._search_path, pool_mode=self._pool_mode)
        )

    async def explain(
        self,
        stmt: Executable[object],
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
        generic_plan: bool = False,
        local_settings: LocalSettings | None = None,
        role: Role | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
            local_settings=local_settings,
            role=role,
        )

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        prepared = prepare_tx_settings(local_settings, role=role)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=prepared,
            max_savepoints=max_savepoints,
        )

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> R:
        if not isinstance(retry, RetryPolicy):
            raise TypeError(f"retry must be a RetryPolicy instance, got {type(retry).__name__}")
        for attempt in range(1, retry.max_attempts + 1):
            try:
                async with self.transaction(
                    isolation=isolation,
                    read_only=read_only,
                    deferrable=deferrable,
                    local_settings=local_settings,
                    max_savepoints=max_savepoints,
                    role=role,
                ) as tx:
                    # typing-boundary: overload correlates read_only bool with tx callback type
                    return await cast(Callable[[ReadTransaction], Awaitable[R]], fn)(tx)
            except RetryablePgError:
                if attempt == retry.max_attempts:
                    raise
                if retry.base_delay > 0 and retry.max_delay > 0:
                    cap = min(retry.max_delay, retry.base_delay * (2 ** (attempt - 1)))
                    await asyncio.sleep(random.uniform(0.0, cap))  # noqa: S311 — backoff jitter
        raise AssertionError(
            "unreachable"
        )  # pragma: no cover - max_attempts >= 1 always exits loop


class DualPool:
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

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return await self._tx.one(stmt)

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._tx.one_or_none(stmt)

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._tx.all(stmt)

    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        return await self._tx.scalar(target)

    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        return await self._tx.scalars(stmt)

    async def execute(self, stmt: Executable[object]) -> int:
        return await self._tx.execute(stmt)

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.transaction(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=local_settings,
            max_savepoints=max_savepoints,
            role=role,
        )

    def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.read_transaction(
            isolation=isolation,
            deferrable=deferrable,
            local_settings=local_settings,
            role=role,
        )

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return self._tx.pipeline()

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        return self._tx.as_role(role, local_settings=local_settings)

    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[str]]: ...

    @overload
    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T],
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...

    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T] | None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]] | AbstractAsyncContextManager[Listener[str]]:
        if into is None:
            return self._direct.listen(channel, *extra_channels, auto_reconnect=auto_reconnect)
        return self._direct.listen(
            channel, *extra_channels, into=into, auto_reconnect=auto_reconnect
        )
