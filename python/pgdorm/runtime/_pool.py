import asyncio
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import ClassVar, Literal, cast, overload

from pgdorm._pgdorm import RetryablePgError, RustCompiledDdl
from pgdorm.enums import IsolationLevel, OnCommit, PoolMode
from pgdorm.model import (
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
from pgdorm.runtime._extensions import create_all_tables, drop_all_tables, unpack_schema_targets
from pgdorm.runtime._partitions import execute_detach_partition
from pgdorm.runtime._pipeline import Pipeline
from pgdorm.runtime._rbac_bootstrap import (
    bootstrap_rbac_and_rls,
    extract_registry_roles,
    needs_rbac_bootstrap,
)
from pgdorm.runtime._read_pool import ReadPool
from pgdorm.runtime._scoped import ScopedPool
from pgdorm.runtime._trace import ExplainPlan
from pgdorm.runtime._tx import (
    LocalSettings,
    ReadTransaction,
    Transaction,
    _PipelineContext,
    _TxContext,
    prepare_tx_settings,
)
lazy from pgdorm.runtime._listen import Listener, build_payload_decoder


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
        validate_schema_set(phys, roles=roles)
        if self._pool_mode is PoolMode.TRANSACTION and (
            bad := next((t for t in phys if t.__pg_temp_mode__ is OnCommit.DELETE_ROWS), None)
        ):
            raise SchemaLintError(
                f"{bad.__name__} uses on_commit=OnCommit.DELETE_ROWS, which is "
                "incompatible with pool_mode=PoolMode.TRANSACTION; use "
                "on_commit=OnCommit.DROP instead."
            )
        async with self.transaction() as tx:
            executed = await create_all_tables(tx, phys, search_path=self._search_path)
        if needs_rbac_bootstrap(phys, roles):
            executed.extend(
                await bootstrap_rbac_and_rls(
                    self._rust,
                    phys,
                    roles,
                    search_path=self._search_path,
                    pool_mode=self._pool_mode,
                )
            )
        return executed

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
        bounds: PartitionBounds | None = None,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        ddl = compile_create_partition(
            parent,
            name=name,
            bounds=bounds,
            for_values=for_values,
            default=default,
            search_path=self._search_path,
        )
        await self._rust.execute_ddl(ddl)
        return ddl.sql

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds | None = None,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        """Attach an existing table as a partition of `parent`."""
        ddl = compile_attach_partition(
            parent,
            partition,
            bounds=bounds,
            for_values=for_values,
            default=default,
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
    ) -> ExplainPlan:
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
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
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
    ) -> R: ...

    async def retry_transaction[R](  # noqa: PLR0913 — grandfathered public API (archmap budget: 9)
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
    ) -> R:
        validate_retry_args(max_attempts, base_delay, max_delay)
        for attempt in range(1, max_attempts + 1):
            try:
                async with self.transaction(
                    isolation=isolation,
                    read_only=read_only,
                    deferrable=deferrable,
                    local_settings=local_settings,
                    max_savepoints=max_savepoints,
                ) as tx:
                    # typing-boundary: overload correlates read_only bool with tx callback type
                    return await cast(Callable[[ReadTransaction], Awaitable[R]], fn)(tx)
            except RetryablePgError:
                if attempt == max_attempts:
                    raise
                if base_delay > 0 and max_delay > 0:
                    cap = min(max_delay, base_delay * (2 ** (attempt - 1)))
                    await asyncio.sleep(random.uniform(0.0, cap))  # noqa: S311 — backoff jitter
        raise AssertionError(
            "unreachable"
        )  # pragma: no cover - max_attempts >= 1 always exits loop
