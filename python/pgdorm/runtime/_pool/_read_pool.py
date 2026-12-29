"""Read-only PostgreSQL connection pool facade (`ReadPool`)."""

from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Literal, Self, overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import (
    BoundCol,
    Col,
    Expr,
    ExprBase,
    FrozenRegistry,
    PartitionBounds,
    Registry,
    RegistryItem,
    Role,
    SchemaLintError,
    Table,
)
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, ReadQuery, Select, select_expr
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._exec import (
    Connection,
    MissingErrorArg,
    ReadPipeline,
    ReadTransaction,
    RowStream,
    _TxContext,
    check_one,
    check_one_or_none,
    compile_for_pool,
    execute_attach_partition,
    execute_create_all,
    execute_create_database,
    execute_create_partitions,
    execute_create_schema,
    execute_detach_partition,
    execute_drop_all,
    execute_drop_database,
    execute_drop_schema,
    execute_simulate_scale,
    execute_standalone_ddl,
    hydrate_result,
    prepare_tx_settings,
    resolve_tx_options,
    run_describe_on_pool,
    run_describe_raw_on_pool,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    run_verify_prepared_on_pool,
    run_verify_schema_on_pool,
    stream_from_pool,
    unpack_scalar_list,
)
from pgdorm.runtime._pool._listener import _ListenContext
from pgdorm.runtime._pool._scoped import _MISSING, ScopedReadPool
from pgdorm.runtime._primitives import (
    AfterConnectHook,
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    LocalSettings,
    PgConnection,
    PgKeyValue,
    PgWireError,
    PoolConfig,
    PoolEngine,
    PoolStats,
    PreparedVerifyReport,
    QueryDescription,
    RawDescribeOutcome,
    TelemetryHook,
    Trace,
    TxOptions,
    extract_scalar_row,
    format_search_path,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
    translate_wire_error,
    validate_positive_int,
)


def make_after_connect_adapter(
    after_hook: AfterConnectHook | None,
    search_path: str | None,
) -> Callable[[PgConnection, PoolEngine], Awaitable[None]] | None:
    if after_hook is None:
        return None

    async def _run_after(conn: PgConnection, eng: PoolEngine) -> None:
        await after_hook(Connection(conn, engine=eng, search_path=search_path))

    return _run_after


def normalize_search_path_arg(
    search_path: str | Sequence[str] | None,
) -> tuple[str | None, str | None]:
    if search_path is None:
        return None, None
    if isinstance(search_path, str):
        parts = [p.strip() for p in search_path.split(",") if p.strip()]
        if len(parts) == 1:
            return parts[0], format_search_path(parts[0])
        return None, format_search_path(parts)
    items = list(search_path)
    if not items:
        return None, None
    primary = items[0] if len(items) == 1 else None
    return primary, format_search_path(items)


class _PoolDdlMixin:
    """DDL, schema, database, partition, and catalog-stats helpers on `Pool`."""

    __slots__ = ()
    _engine: PoolEngine
    _registry: Registry | FrozenRegistry | None
    _search_path: str | None

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        await execute_standalone_ddl(self._engine, ddl)

    async def _deallocate_all(self) -> None:
        await self._engine.deallocate_all()

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._engine.debug_leave_conn_in_tx()

    def _resolve_ddl_targets(self, targets: tuple[RegistryItem, ...]) -> tuple[RegistryItem, ...]:
        if targets:
            return targets
        return (self._registry,) if self._registry is not None else ()

    async def create_all(self, *targets: RegistryItem) -> list[str]:
        return await execute_create_all(
            self._engine, self._resolve_ddl_targets(targets), search_path=self._search_path
        )

    async def drop_all(self, *targets: RegistryItem, cascade: bool = False) -> list[str]:
        return await execute_drop_all(
            self._engine, self._resolve_ddl_targets(targets), cascade=cascade
        )

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str:
        return await execute_create_schema(self._engine, name, if_not_exists=if_not_exists)

    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str:
        return await execute_drop_schema(self._engine, name, if_exists=if_exists, cascade=cascade)

    async def create_database(
        self,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> str:
        return await execute_create_database(
            self._engine, name, template=template, strategy=strategy
        )

    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str:
        return await execute_drop_database(self._engine, name, if_exists=if_exists, force=force)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        sqls = await execute_create_partitions(
            self._engine, parent, [(name, bounds)], if_not_exists=if_not_exists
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
            self._engine, parent, specs, if_not_exists=if_not_exists
        )

    async def detach_partition(
        self,
        parent: type[Table],
        name: type[Table] | str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str:
        return await execute_detach_partition(
            self._engine, parent, name, concurrently=concurrently, finalize=finalize
        )

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        return await execute_attach_partition(self._engine, parent, partition, bounds=bounds)

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        await execute_simulate_scale(self._engine, table, relpages=relpages, reltuples=reltuples)


async def _verify_schema_on_connect(pool: ReadPool) -> None:
    report = await pool.verify_schema()
    if not report.ok:
        raise SchemaLintError(report.format_text())


class ReadPool:
    """Read-only async PostgreSQL connection pool enforcing `BEGIN READ ONLY`."""

    __slots__ = ("_engine", "_owns_pool", "_pool_mode", "_registry", "_search_path")
    _read_only_pool: bool = True

    def __init__(self, *args: object, **kwargs: object) -> None:
        _ = kwargs
        cls_name = type(self).__name__
        if args and isinstance(args[0], str):
            raise TypeError(
                f"Use `await pg.{cls_name}.connect(dsn)` to open a {cls_name} "
                f"instead of calling {cls_name}(dsn)"
            )
        arg_t = type(args[0]).__name__ if args else "no arguments"
        raise TypeError(f"{cls_name}() cannot be constructed directly from {arg_t}")

    @classmethod
    def _from_engine(
        cls,
        engine: PoolEngine,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        owns_pool: bool = True,
        registry: Registry | FrozenRegistry | None = None,
    ) -> Self:
        inst = cls.__new__(cls)
        inst._engine = engine
        inst._search_path = search_path
        inst._pool_mode = pool_mode
        inst._owns_pool = owns_pool
        inst._registry = registry
        return inst

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 10,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        prepared_statements: bool = True,
        telemetry: TelemetryHook | None = None,
        config: PoolConfig | None = None,
    ) -> Self:
        validate_positive_int(max_size, "max_size", min_val=1)
        cfg = config or PoolConfig()
        if not isinstance(pool_mode, PoolMode):
            raise TypeError(f"pool_mode must be a PoolMode enum member, got {pool_mode!r}")
        mode = pool_mode
        if cfg.after_connect is not None and mode is PoolMode.TRANSACTION:
            raise ValueError(
                "after_connect is incompatible with pool_mode=PoolMode.TRANSACTION "
                "(session state does not persist across transactions)"
            )
        if cfg.startup_timeout_pairs() and mode is PoolMode.TRANSACTION:
            raise ValueError(
                "PoolConfig timeout settings (statement_timeout, lock_timeout, "
                "idle_in_transaction_session_timeout) are incompatible with "
                "pool_mode=PoolMode.TRANSACTION (session GUCs do not persist across "
                "transactions and are rejected by PgBouncer); pass them via TxOptions(...) instead"
            )
        sp_str, sp_sql = normalize_search_path_arg(search_path)
        after_adapter = make_after_connect_adapter(cfg.after_connect, sp_str)

        eff_prepared = (
            cfg.prepared_statements if cfg.prepared_statements is not None else prepared_statements
        )
        engine = await PoolEngine.create(
            dsn,
            max_size=max_size,
            search_path_sql=sp_sql,
            pool_mode=mode,
            prepared_statements=eff_prepared,
            config=cfg,
            after_connect_adapter=after_adapter,
        )
        if telemetry is not None:
            engine.set_telemetry(telemetry)
        pool = cls._from_engine(
            engine,
            search_path=sp_str,
            pool_mode=mode,
            owns_pool=True,
            registry=cfg.registry,
        )
        if cfg.verify_schema_on_connect:
            try:
                await _verify_schema_on_connect(pool)
            except BaseException:
                await pool.close()
                raise
        return pool

    @property
    def registry(self) -> Registry | FrozenRegistry | None:
        return self._registry

    @property
    def dsn(self) -> str:
        return self._engine.dsn

    @property
    def search_path(self) -> str | None:
        return self._search_path

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def prepared_statements(self) -> bool:
        return self._engine.prepared_statements

    @property
    def server_version(self) -> str:
        return self._engine.server_version

    @property
    def server_version_num(self) -> int:
        return self._engine.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._engine.server_version_num >= 190_000

    @property
    def tls_active(self) -> bool:
        return self._engine.tls_active

    @property
    def channel_binding(self) -> bool:
        return self._engine.channel_binding

    def __repr__(self) -> str:
        mode = self._pool_mode.value
        return f"{type(self).__name__}(mode={mode!r}, dsn={self._engine.redacted_dsn!r})"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_pool:
            await self._engine.close()

    def drain(self) -> None:
        self._engine.drain()

    def stats(self) -> PoolStats:
        return self._engine.stats()

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._engine.set_telemetry(hook)

    def trace(self) -> Trace:
        return Trace(self._engine.pool_id)

    def compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedReadPool:
        prepared = prepare_tx_settings(local_settings, role=role)
        assert prepared is not None
        return ScopedReadPool(
            self._engine,
            role=role,
            base_settings=tuple(prepared.items()),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    async def all[T](self, stmt: ReadQuery[T]) -> list[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return hydrate_result(res, stmt)

    async def one[T](self, stmt: ReadQuery[T], *, error: MissingErrorArg = None) -> T:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )

    async def one_or_none[T](self, stmt: ReadQuery[T]) -> T | None:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )

    async def scalar[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))

    async def scalar_or_none[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def scalars[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_pool(stmt, self._search_path)
        out = await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=False, read_only=True
        )
        assert out is not None
        return out

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_pool(stmt, self._search_path)
        out = await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=True, allow_none=False, read_only=True
        )
        assert out is not None
        return out

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        compiled = compile_for_pool(stmt, self._search_path)
        return await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=True, allow_none=True, read_only=True
        )

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        tbl, stmt, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=self._read_only_pool)
        rows = hydrate_rows(res.rows, res.columns, target=tbl)
        return check_one_or_none(rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, value: object = _MISSING) -> bool:
        stmt, compiled = prepare_exists_query(
            target,
            None if value is _MISSING else value,
            has_value=(value is not _MISSING),
            search_path=self._search_path,
        )
        res = await run_pool_query(self._engine, stmt, compiled, read_only=self._read_only_pool)
        return bool(extract_scalar_row(hydrate_rows(res.rows, res.columns)[0]))

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        return stream_from_pool(
            self._engine, stmt, compiled, batch_size=batch_size, read_only=self._read_only_pool
        )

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
        compiled = compile_for_pool(stmt, self._search_path)
        local_settings: tuple[tuple[str, str], ...] = ()
        if options is not None and (options.role is not None or options.local_settings is not None):
            prepared = prepare_tx_settings(options.local_settings, role=options.role)
            local_settings = tuple(prepared.items()) if prepared is not None else ()
        conn = await self._engine.acquire()
        try:
            return await run_explain_on_conn(
                conn,
                self._engine,
                compiled,
                options=options,
                policy=policy,
                force_read_only=self._read_only_pool,
                local_settings=local_settings,
            )
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc
        finally:
            self._engine.release(conn)

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    async def describe[T](self, stmt: Executable[T] | PreparedQuery[T]) -> QueryDescription:
        """Describe parameter and result column metadata via PG `Describe` with zero execution."""
        return await run_describe_on_pool(self._engine, stmt, search_path=self._search_path)

    async def verify_prepared[T](
        self,
        queries: Sequence[Executable[T] | PreparedQuery[T]] | None = None,
    ) -> PreparedVerifyReport:
        """Verify prepared/compiled query contracts in 1 RTT via zero-execution PG `Describe`."""
        return await run_verify_prepared_on_pool(
            self._engine, queries, search_path=self._search_path
        )

    async def verify_schema(
        self,
        registry: Registry | FrozenRegistry | None = None,
    ) -> PreparedVerifyReport:
        """Verify bound or explicit `Registry` tables/columns in 1 RTT via PG `Describe`."""
        target = self._registry if registry is None else registry
        return await run_verify_schema_on_pool(self._engine, target, search_path=self._search_path)

    async def _describe_raw(
        self, stmts: Sequence[tuple[str, tuple[int, ...]]]
    ) -> list[RawDescribeOutcome]:
        return await run_describe_raw_on_pool(self._engine, stmts)

    def pipeline(self) -> ReadPipeline:
        return ReadPipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=True,
        )

    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]:
        resolved = resolve_tx_options(options, role=role, force_read_only=True)
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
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
            self._engine,
            channel,
            extra_channels,
            auto_reconnect=auto_reconnect,
        )

    @overload
    def listen[P1](
        self, channel: Channel[P1], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1]: ...

    @overload
    def listen[P1, P2](
        self, ch1: Channel[P1], ch2: Channel[P2], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1 | P2]: ...

    @overload
    def listen[P1, P2, P3](
        self,
        ch1: Channel[P1],
        ch2: Channel[P2],
        ch3: Channel[P3],
        /,
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P1 | P2 | P3]: ...

    @overload
    def listen[P1, P2, P3, P4](
        self,
        ch1: Channel[P1],
        ch2: Channel[P2],
        ch3: Channel[P3],
        ch4: Channel[P4],
        /,
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P1 | P2 | P3 | P4]: ...

    @overload
    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: Channel[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...

    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: Channel[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]:
        return self._listen_impl(channel, extra_channels, auto_reconnect=auto_reconnect)
