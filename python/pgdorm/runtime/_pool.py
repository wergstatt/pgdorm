import asyncio
import random
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import TracebackType
from typing import ClassVar, Literal, Self, cast, overload

from pgdorm._pgdorm import (
    ArrowStream,
    PostgresError,
    RetryablePgError,
    RustCompiledDdl,
    RustCompiledQuery,
    RustPgType,
    RustPool,
    RustRowStream,
    RustSession,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.enums import IsolationLevel, PoolMode, _require_enum, _require_opt_enum
from pgdorm.model import SchemaLintError, Table, validate_schema_set
from pgdorm.query import (
    Executable,
    HydrationTarget,
    Select,
    compile_create_partition,
    compile_type_table_seed,
    func,
    lit,
    select_expr,
)
from pgdorm.query import cast as sql_cast
from pgdorm.runtime._exec_helpers import validate_retry_args
from pgdorm.runtime._executors import (
    Connection,
    ReadTransaction,
    RowStream,
    Transaction,
    _PipelineContext,
    _ReadExecutor,
    _WriteExecutor,
)
from pgdorm.runtime._extensions import install_required_extensions
from pgdorm.runtime._pipeline import PipeHandle, Pipeline
from pgdorm.runtime._split import (
    SplitRelationProto,
    SplitResult,
    build_child_queries,
    group_split_children,
)
from pgdorm.runtime._trace import ExplainPlan, Trace, wire_flush_from_raw
lazy from pgdorm.runtime._listen import Listener
lazy from pgdorm.runtime._telemetry import PoolStats, TelemetryHook


class _TxContext(AbstractAsyncContextManager[ReadTransaction]):
    """Slotted tx CM shared by `ReadPool` and `Pool`; skips commit after `pipeline(commit=True)`."""

    __slots__ = (
        "_deferrable",
        "_isolation",
        "_local_settings",
        "_max_savepoints",
        "_pool",
        "_read_only",
        "_rust_tx",
        "_tx",
    )

    def __init__(
        self,
        pool: ReadPool,
        *,
        isolation: IsolationLevel | None,
        read_only: bool,
        deferrable: bool,
        local_settings: Mapping[str, str] | None,
        max_savepoints: int = 64,
    ) -> None:
        _require_opt_enum(isolation, IsolationLevel, param="isolation")
        self._pool = pool
        self._isolation = isolation
        self._read_only = read_only
        self._deferrable = deferrable
        self._local_settings = local_settings
        self._max_savepoints = max_savepoints
        self._rust_tx: RustTx | None = None
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> ReadTransaction:
        settings = list(self._local_settings.items()) if self._local_settings else None
        rust_tx = await self._pool._rust.begin(
            isolation=self._isolation,
            read_only=self._read_only,
            deferrable=self._deferrable,
            local_settings=settings,
            max_savepoints=self._max_savepoints,
        )
        self._rust_tx = rust_tx
        tx_cls: type[ReadTransaction] = ReadTransaction if self._read_only else Transaction
        tx = tx_cls(rust_tx, search_path=self._pool._search_path, pool_mode=self._pool._pool_mode)
        self._tx = tx
        return tx

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        rust_tx = self._rust_tx
        tx = self._tx
        assert rust_tx is not None
        if exc_type is not None:
            if isinstance(tx, Transaction):
                tx._clear_on_commit()
            await rust_tx.rollback()
        else:
            if not (isinstance(tx, Transaction) and tx._committed):
                await rust_tx.commit()
            if isinstance(tx, Transaction) and tx._on_commit_callbacks:
                await tx._run_on_commit()


class ReadPool(_ReadExecutor):
    """Read-only pool enforcing `BEGIN READ ONLY` at runtime and rejecting writes statically."""

    __slots__ = ("_owns_pool", "_pool_mode", "_rust", "_search_path")
    _read_only_wrap: ClassVar[bool] = True

    def __init__(
        self,
        rust_pool: RustPool,
        search_path: str | None = None,
        *,
        pool_mode: PoolMode = PoolMode.DIRECT,
        owns_pool: bool = True,
    ) -> None:
        _require_enum(pool_mode, PoolMode, param="pool_mode")
        self._rust: RustPool = rust_pool
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode
        self._owns_pool = owns_pool

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        prepared_statements: bool = True,
        prepare_threshold: int = 1,
        acquire_timeout: float | None = 30.0,
        max_waiting: int | None = None,
        max_queries: int | None = None,
        max_lifetime: float | None = None,
        idle_timeout: float | None = None,
        test_before_acquire: bool = False,
        application_name: str | None = None,
        after_connect: Callable[[Connection], Awaitable[None]] | None = None,
        telemetry: TelemetryHook | None = None,
        password: str | Callable[[], str | Awaitable[str]] | None = None,
    ) -> Self:
        _require_enum(pool_mode, PoolMode, param="pool_mode")
        if isinstance(search_path, str):
            default_schema: str | None = search_path
            wire_search_path: str | list[str] | None = search_path
        else:
            schemas = list(search_path) if search_path is not None else []
            default_schema = schemas[0] if len(schemas) == 1 else None
            wire_search_path = schemas or None
        wrapped_hook: Callable[[RustSession], Awaitable[None]] | None = None
        if after_connect is not None:
            user_cb = after_connect

            async def _run_after_connect(rust_sess: RustSession) -> None:
                await user_cb(Connection(rust_sess, search_path=default_schema))

            wrapped_hook = _run_after_connect

        rust_pool = await RustPool.connect(
            {
                "dsn": dsn,
                "max_size": max_size,
                "search_path": wire_search_path,
                "pool_mode": pool_mode,
                "prepared_statements": prepared_statements,
                "prepare_threshold": prepare_threshold,
                "acquire_timeout": acquire_timeout,
                "max_waiting": max_waiting,
                "max_queries": max_queries,
                "max_lifetime": max_lifetime,
                "idle_timeout": idle_timeout,
                "test_before_acquire": test_before_acquire,
                "application_name": application_name,
                "after_connect": wrapped_hook,
                "password": password,
            }
        )
        pool = cls(rust_pool, search_path=default_schema, pool_mode=pool_mode, owns_pool=True)
        if telemetry is not None:
            pool.set_telemetry(telemetry)
        return pool

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> Sequence[object]:
        if not self._read_only_wrap:
            return await _ReadExecutor._run_read_compiled(self, compiled, hydrate_cls=hydrate_cls)
        # Fuses `BEGIN READ ONLY` + query + `COMMIT` into 1 single wire RTT.
        rust_tx = await self._rust.begin(read_only=True)
        try:
            results = await rust_tx.execute_pipeline(
                [compiled],
                commit=True,
                hydrate_classes=[hydrate_cls],
            )
        except BaseException:
            await rust_tx.rollback()
            raise
        rows, _ = results[0]
        return rows

    async def _run_read_json(
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        if not self._read_only_wrap:
            return await self._rust.execute_json(compiled, single_object, server_mode)
        async with self.read_transaction() as tx:
            return await tx._rust.execute_json(compiled, single_object, server_mode)

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        if not self._read_only_wrap:
            return await _ReadExecutor._run_read_arrow(self, compiled)
        async with self.read_transaction() as tx:
            return await tx._rust.execute_arrow(compiled)

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> ArrowStream:
        if not self._read_only_wrap:
            return await _ReadExecutor._run_copy_to_arrow(
                self, copy_sql, col_specs, batch_size=batch_size
            )
        async with self.read_transaction() as tx:
            return await tx._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    def _stream_compiled[RetT](
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: HydrationTarget,
    ) -> RowStream[RetT]:
        if not self._read_only_wrap:
            return _ReadExecutor._stream_compiled(
                self, compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
            )
        tx_box: list[RustTx] = []

        async def _open() -> RustRowStream:
            rust_tx = await self._rust.begin(read_only=True)
            tx_box.append(rust_tx)
            return await rust_tx.open_stream(
                compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
            )

        async def _close() -> None:
            if tx_box:
                await tx_box.pop().commit()

        return RowStream(_open, on_close=_close)

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        if hook is None:
            self._rust.set_telemetry_callback(None)
        else:
            self._rust.set_telemetry_callback(lambda raw: hook.on_flush(wire_flush_from_raw(raw)))

    def stats(self) -> PoolStats:
        return PoolStats.from_raw(self._rust.stats())

    @property
    def server_version(self) -> str:
        return self._rust.server_version

    @property
    def server_version_num(self) -> int:
        return self._rust.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._rust.is_pg19

    @property
    def tls_active(self) -> bool:
        return self._rust.tls_active

    @property
    def channel_binding(self) -> bool:
        return self._rust.channel_binding

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def prepared_statements(self) -> bool:
        return self._rust.prepared_statements

    def drain(self) -> None:
        """Gracefully retire all idle and currently checked-out connections on release."""
        self._rust.drain()

    async def close(self) -> None:
        if self._owns_pool:
            self._rust.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def explain(
        self,
        stmt: Executable[object],
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
    ) -> ExplainPlan:
        compiled = self._compile(stmt)
        raw_json = await self._rust.explain_compiled(
            compiled,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
        )
        return ExplainPlan(compiled.sql, raw_json)

    def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return _TxContext(
            self,
            isolation=isolation,
            read_only=True,
            deferrable=deferrable,
            local_settings=local_settings,
        )

    async def split_load[ParentT: Table](
        self,
        parent_stmt: Select[ParentT],
        *,
        relations: Sequence[SplitRelationProto],
        dedup: bool = True,
    ) -> SplitResult[ParentT]:
        """Load parents + N child collections under REPEATABLE READ in 2 total RTTs."""
        rust_tx = await self._rust.begin(isolation=IsolationLevel.REPEATABLE_READ, read_only=True)
        try:
            tx = ReadTransaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
            parents = await tx.all(parent_stmt)
            if not parents or not relations:
                await rust_tx.commit()
                return SplitResult(
                    parents=tuple(parents),
                    children={r.name: {} for r in relations},
                )
            child_specs = build_child_queries(parents, relations)
            handles: list[tuple[SplitRelationProto, PipeHandle[Table]]] = []
            async with _PipelineContext(
                Pipeline(
                    rust_tx,
                    search_path=self._search_path,
                    pool_mode=self._pool_mode,
                    commit=True,
                )
            ) as pipe:
                for rel, q in child_specs:
                    handles.append((rel, pipe.add(q)))
            grouped = group_split_children(
                parents,
                [(rel, h.all()) for rel, h in handles],
                dedup=dedup,
            )
            return SplitResult(parents=tuple(parents), children=grouped)
        except BaseException:
            await rust_tx.rollback()
            raise

    @asynccontextmanager
    async def trace(self) -> AsyncGenerator[Trace]:
        recorder = RustTraceRecorder()
        tr = Trace(recorder)
        prev = self._rust.set_observer(recorder)
        try:
            yield tr
        finally:
            self._rust.set_observer(prev)
            tr._finalize()


class Pool(_WriteExecutor, ReadPool):
    """Read-write connection pool; call `pool.read_only()` to obtain a narrowed `ReadPool` view."""

    __slots__ = ()
    _read_only_wrap: ClassVar[bool] = False

    def read_only(self) -> ReadPool:
        """Return a zero-copy `ReadPool` view sharing this pool without closing it on exit."""
        return ReadPool(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            owns_pool=False,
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

    async def _deallocate_all(self) -> None:
        await self._rust.execute_ddl(RustCompiledDdl.deallocate_all())

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._rust._debug_leave_conn_in_tx()

    async def create_all(self, *tables: type[Table]) -> list[str]:
        validate_schema_set(tables)
        async with self.transaction() as tx:
            executed = await install_required_extensions(tx, tables)
            for tbl in tables:
                ddls = RustCompiledDdl.create_table_from_ir(
                    tbl._to_ir_spec(),
                    default_schema=self._search_path,
                )
                for ddl in ddls:
                    try:
                        await tx._execute_ddl(ddl)
                    except PostgresError as err:
                        if err.sqlstate == "42704" and 'access method "gist"' in err.message:
                            raise SchemaLintError(
                                f"Table {tbl.__name__!r}: a WITHOUT OVERLAPS key column type "
                                "has no GiST operator class, even with `btree_gist`."
                            ) from err
                        raise
                    executed.append(ddl.sql)
                if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
                    target_schema = tbl.__pg_schema__ or self._search_path
                    seed_sql, compiled = compile_type_table_seed(tbl, search_path=target_schema)
                    await tx._execute_compiled(compiled)
                    executed.append(seed_sql)
        return executed

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        """Inject synthetic planner statistics via `pg_restore_relation_stats`."""
        schema = table.__pg_schema__ or self._search_path or "public"
        stmt = select_expr(
            func(
                "pg_restore_relation_stats",
                lit("schemaname"),
                lit(schema),
                lit("relname"),
                lit(table.__pg_table__),
                lit("relpages"),
                sql_cast(lit(int(relpages)), "int4"),
                lit("reltuples"),
                sql_cast(lit(float(reltuples)), "float4"),
            )
        )
        await self.execute(stmt)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        ddl = compile_create_partition(
            parent,
            name=name,
            for_values=for_values,
            default=default,
            search_path=self._search_path,
        )
        await self._rust.execute_ddl(ddl)
        return ddl.sql

    @asynccontextmanager
    async def listen(self, channel: str, *extra_channels: str) -> AsyncGenerator[Listener]:
        rust_listener = await self._rust.listen([channel, *extra_channels])
        listener = Listener(rust_listener)
        try:
            yield listener
        finally:
            await listener.close()

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return _PipelineContext(
            Pipeline(self._rust, search_path=self._search_path, pool_mode=self._pool_mode)
        )

    def _transaction_cm(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return _TxContext(
            self,
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=local_settings,
            max_savepoints=max_savepoints,
        )

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._transaction_cm(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=local_settings,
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
        local_settings: Mapping[str, str] | None = None,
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
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R:
        validate_retry_args(max_attempts, base_delay, max_delay)
        for attempt in range(1, max_attempts + 1):
            try:
                async with self._transaction_cm(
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
                    await asyncio.sleep(random.uniform(0.0, cap))
        raise AssertionError(
            "unreachable"
        )  # pragma: no cover - max_attempts >= 1 always exits loop
