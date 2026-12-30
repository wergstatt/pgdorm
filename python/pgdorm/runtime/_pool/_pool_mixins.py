"""Shared pool-level query, inspection, LISTEN, transaction, and DDL mixins."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import FrozenRegistry, PartitionBounds, Registry, RegistryItem, Role, Table
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, ReadQuery
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._exec import (
    BEGIN_SILENT_WIRE_STMT,
    Pipeline,
    ReadPipeline,
    ReadTransaction,
    RowStream,
    Transaction,
    TxEnvelope,
    _ReadExecutor,
    _TxContext,
    _WriteExecutor,
    execute_attach_partition,
    execute_create_all,
    execute_create_database,
    execute_create_partitions,
    execute_create_schema,
    execute_detach_partition,
    execute_drop_all,
    execute_drop_database,
    execute_drop_partition,
    execute_drop_schema,
    execute_simulate_scale,
    execute_standalone_ddl,
    prepare_tx_settings,
    resolve_tx_options,
    run_copy_in_standalone,
    run_describe_on_pool,
    run_describe_raw_on_pool,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    run_retry_transaction,
    run_verify_prepared_on_pool,
    run_verify_schema_on_pool,
    stream_from_pool,
)
from pgdorm.runtime._pool._listener import _ListenContext
from pgdorm.runtime._primitives import (
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgWireError,
    PoolEngine,
    PreparedVerifyReport,
    QueryDescription,
    RawDescribeOutcome,
    RetryPolicy,
    Trace,
    TxOptions,
    WireStmtResult,
    translate_wire_error,
)

type _Ch[P] = Channel[P]
type _TxOpt = TxOptions | None
type _OptRole = Role | None
type _OptRetry = RetryPolicy | None


class _PoolReadMixin(_ReadExecutor):
    """Pool-backed read execution substrate shared by ReadPool, Scoped*, Pool, and DualPool."""

    __slots__ = ()
    _engine: PoolEngine
    _pool_mode: PoolMode
    _read_only_pool: bool = True
    _base_settings: tuple[tuple[str, str], ...] = ()
    _base_envelope: TxEnvelope | None = None

    @property
    def _exec_engine(self) -> PoolEngine:
        return self._engine

    @property
    def _exec_pool_mode(self) -> PoolMode:
        return self._pool_mode

    def trace(self, *, per_statement_timing: bool = False) -> Trace:
        return Trace(self._exec_engine.pool_id, per_statement_timing=per_statement_timing)

    def _exec_query(
        self, stmt: Executable[object], compiled: CompiledQuery
    ) -> Awaitable[WireStmtResult]:
        return run_pool_query(
            self._exec_engine,
            stmt,
            compiled,
            read_only=self._read_only_pool,
            local_settings=self._base_settings,
            envelope=self._base_envelope,
        )

    def _exec_json_query(
        self,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        mode: JsonMode,
        single: bool,
        allow_none: bool,
    ) -> Awaitable[bytes | None]:
        return run_pool_json(
            self._exec_engine,
            stmt,
            compiled,
            mode=mode,
            single=single,
            allow_none=allow_none,
            read_only=self._read_only_pool,
            local_settings=self._base_settings,
        )

    def _resolve_explain_settings(
        self, options: ExplainOptions | None
    ) -> tuple[tuple[str, str], ...]:
        if options is not None and (options.role is not None or options.local_settings is not None):
            prepared = prepare_tx_settings(options.local_settings, role=options.role)
            return tuple(prepared.items()) if prepared is not None else ()
        return ()

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        if options is not None and not isinstance(options, ExplainOptions):
            raise TypeError(
                f"options must be an ExplainOptions instance, got {type(options).__name__}"
            )
        compiled = self._compile(stmt)
        local_settings = self._resolve_explain_settings(options)
        engine = self._exec_engine
        conn = await engine.acquire()
        try:
            return await run_explain_on_conn(
                conn,
                engine,
                compiled,
                options=options,
                policy=policy,
                force_read_only=self._read_only_pool,
                local_settings=local_settings,
            )
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc
        finally:
            engine.release(conn)

    def _exec_stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = self._compile(stmt)
        return stream_from_pool(
            self._exec_engine,
            stmt,
            compiled,
            batch_size=batch_size,
            read_only=self._read_only_pool,
            local_settings=self._base_settings,
        )

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]:
        return self._exec_stream(stmt, batch_size=batch_size)

    def pipeline(self) -> ReadPipeline:
        return ReadPipeline(
            self._exec_engine,
            search_path=self._search_path,
            pool_mode=self._exec_pool_mode,
            read_only=True,
            local_settings=self._base_settings,
        )


class _PoolWriteMixin(_WriteExecutor, _PoolReadMixin):
    """Pool-backed read-write execution substrate shared by Pool, ScopedPool, and DualPool."""

    __slots__ = ()
    _read_only_pool: bool = False
    _atomic_single_dml: bool = True

    def _atomic_dml_engine(self) -> tuple[PoolEngine, Sequence[tuple[str, str]]]:
        return self._exec_engine, self._base_settings

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]:
        return self._exec_stream(stmt, batch_size=batch_size)

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        return await run_copy_in_standalone(
            self._exec_engine,
            table,
            rows,
            by_name=by_name,
            exclude=exclude,
            search_path=self._search_path,
            local_settings=self._base_settings,
        )

    def pipeline(self) -> Pipeline:
        return Pipeline(
            self._exec_engine,
            search_path=self._search_path,
            pool_mode=self._exec_pool_mode,
            read_only=False,
            local_settings=self._base_settings,
        )


class _PoolInspectListenMixin(_PoolReadMixin):
    """Describe, schema verification, read_transaction, and LISTEN shared by ReadPool/Pool/Dual."""

    __slots__ = ()
    _registry: Registry | FrozenRegistry | None

    @property
    def _bound_registry(self) -> Registry | FrozenRegistry | None:
        return self._registry

    @property
    def _listen_engine(self) -> PoolEngine:
        return self._exec_engine

    async def describe[T](self, stmt: Executable[T] | PreparedQuery[T]) -> QueryDescription:
        """Describe parameter and result column metadata via PG `Describe` with zero execution."""
        return await run_describe_on_pool(self._exec_engine, stmt, search_path=self._search_path)

    async def verify_prepared[T](
        self,
        queries: Sequence[Executable[T] | PreparedQuery[T]] | None = None,
    ) -> PreparedVerifyReport:
        """Verify prepared/compiled query contracts in 1 RTT via zero-execution PG `Describe`."""
        return await run_verify_prepared_on_pool(
            self._exec_engine, queries, search_path=self._search_path
        )

    async def verify_schema(
        self,
        registry: Registry | FrozenRegistry | None = None,
    ) -> PreparedVerifyReport:
        """Verify bound or explicit `Registry` tables/columns in 1 RTT via PG `Describe`."""
        target = self._bound_registry if registry is None else registry
        return await run_verify_schema_on_pool(
            self._exec_engine, target, search_path=self._search_path
        )

    async def _describe_raw(
        self, stmts: Sequence[tuple[str, tuple[int, ...]]]
    ) -> list[RawDescribeOutcome]:
        return await run_describe_raw_on_pool(self._exec_engine, stmts)

    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]:
        resolved = resolve_tx_options(options, role=role, force_read_only=True)
        return _TxContext(
            self._exec_engine,
            search_path=self._search_path,
            pool_mode=self._exec_pool_mode,
            options=resolved,
            read_only=True,
        )

    def _listen_impl[P](
        self,
        channel: Channel[P],
        extra_channels: tuple[Channel[P], ...],
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]:
        return _ListenContext(
            self._listen_engine,
            channel,
            extra_channels,
            auto_reconnect=auto_reconnect,
        )

    @overload
    def listen[P1](
        self, channel: _Ch[P1], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1]: ...
    @overload
    def listen[P1, P2](
        self, ch1: _Ch[P1], ch2: _Ch[P2], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1 | P2]: ...
    @overload
    def listen[P1, P2, P3](
        self, ch1: _Ch[P1], ch2: _Ch[P2], ch3: _Ch[P3], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1 | P2 | P3]: ...
    @overload
    def listen[P1, P2, P3, P4](
        self,
        ch1: _Ch[P1],
        ch2: _Ch[P2],
        ch3: _Ch[P3],
        ch4: _Ch[P4],
        /,
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P1 | P2 | P3 | P4]: ...
    @overload
    def listen[P](
        self, channel: _Ch[P], *extra_channels: _Ch[P], auto_reconnect: bool = False
    ) -> _ListenContext[P]: ...
    def listen[P](
        self, channel: _Ch[P], *extra_channels: _Ch[P], auto_reconnect: bool = False
    ) -> _ListenContext[P]:
        return self._listen_impl(channel, extra_channels, auto_reconnect=auto_reconnect)


class _PoolTxMixin(_PoolWriteMixin):
    """`transaction()` and `retry_transaction()` with `role=` shared by `Pool` and `DualPool`."""

    __slots__ = ()

    def _open_tx(
        self, options: _TxOpt = None, *, read_only: bool | None = None, role: _OptRole = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        resolved = resolve_tx_options(options, read_only=read_only, role=role)
        return _TxContext(
            self._exec_engine,
            search_path=self._search_path,
            pool_mode=self._exec_pool_mode,
            options=resolved,
            read_only=(resolved.read_only is True),
        )

    @overload
    def transaction(
        self, options: _TxOpt = None, *, read_only: Literal[True], role: _OptRole = None
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: _TxOpt = None,
        *,
        read_only: Literal[False] | None = None,
        role: _OptRole = None,
    ) -> _TxContext[Transaction]: ...
    def transaction(
        self, options: _TxOpt = None, *, read_only: bool | None = None, role: _OptRole = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        return self._open_tx(options, read_only=read_only, role=role)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: _OptRetry = None,
        options: _TxOpt = None,
        read_only: Literal[True],
        role: _OptRole = None,
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: _OptRetry = None,
        options: _TxOpt = None,
        read_only: Literal[False] | None = None,
        role: _OptRole = None,
    ) -> R: ...
    async def retry_transaction[R](
        self,
        fn: Callable[..., Awaitable[R]],
        *,
        retry: _OptRetry = None,
        options: _TxOpt = None,
        read_only: bool | None = None,
        role: _OptRole = None,
    ) -> R:
        return await run_retry_transaction(
            lambda: self._open_tx(options, read_only=read_only, role=role), fn, retry=retry
        )


class _PoolDdlMixin:
    """DDL, schema, database, partition, and catalog-stats helpers shared by Pool and DualPool."""

    __slots__ = ()
    _engine: PoolEngine
    _registry: Registry | FrozenRegistry | None
    _search_path: str | None

    @property
    def _ddl_engine(self) -> PoolEngine:
        return self._engine

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        await execute_standalone_ddl(self._ddl_engine, ddl)

    async def _deallocate_all(self) -> None:
        await self._ddl_engine.deallocate_all()

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._ddl_engine.execute_silent([BEGIN_SILENT_WIRE_STMT])

    def _resolve_ddl_targets(self, targets: tuple[RegistryItem, ...]) -> tuple[RegistryItem, ...]:
        if targets:
            return targets
        return (self._registry,) if self._registry is not None else ()

    async def create_all(
        self, *targets: RegistryItem, lock_timeout: str | None = "2s"
    ) -> list[str]:
        return await execute_create_all(
            self._ddl_engine,
            self._resolve_ddl_targets(targets),
            search_path=self._search_path,
            lock_timeout=lock_timeout,
        )

    async def drop_all(
        self, *targets: RegistryItem, cascade: bool = False, lock_timeout: str | None = "2s"
    ) -> list[str]:
        return await execute_drop_all(
            self._ddl_engine,
            self._resolve_ddl_targets(targets),
            cascade=cascade,
            lock_timeout=lock_timeout,
        )

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str:
        return await execute_create_schema(self._ddl_engine, name, if_not_exists=if_not_exists)

    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str:
        return await execute_drop_schema(
            self._ddl_engine, name, if_exists=if_exists, cascade=cascade
        )

    async def create_database(
        self,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> str:
        return await execute_create_database(
            self._ddl_engine, name, template=template, strategy=strategy
        )

    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str:
        return await execute_drop_database(self._ddl_engine, name, if_exists=if_exists, force=force)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        sqls = await execute_create_partitions(
            self._ddl_engine, parent, [(name, bounds)], if_not_exists=if_not_exists
        )
        return sqls[0]

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        return await execute_create_partitions(
            self._ddl_engine, parent, specs, if_not_exists=if_not_exists
        )

    async def detach_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
        lock_timeout: str | None = "2s",
    ) -> str:
        return await execute_detach_partition(
            self._ddl_engine,
            parent,
            name,
            concurrently=concurrently,
            finalize=finalize,
            lock_timeout=lock_timeout,
        )

    async def drop_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = True,
        if_exists: bool = False,
        lock_timeout: str | None = "2s",
    ) -> str:
        return await execute_drop_partition(
            self._ddl_engine,
            parent,
            name,
            concurrently=concurrently,
            if_exists=if_exists,
            lock_timeout=lock_timeout,
        )

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
        lock_timeout: str | None = "2s",
    ) -> str:
        return await execute_attach_partition(
            self._ddl_engine, parent, partition, bounds=bounds, lock_timeout=lock_timeout
        )

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        await execute_simulate_scale(
            self._ddl_engine, table, relpages=relpages, reltuples=reltuples
        )
