"""Read-only PostgreSQL connection pool facade (`ReadPool`)."""

from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Self, overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Role, Table
from pgdorm.query import BoundQuery, CompiledQuery, ReadQuery, Select, select_expr
from pgdorm.runtime._exec import (
    MissingErrorArg,
    ReadPipeline,
    ReadTransaction,
    RowStream,
    _TxContext,
    check_one,
    check_one_or_none,
    compile_for_pool,
    hydrate_result,
    prepare_tx_settings,
    resolve_tx_options,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    stream_from_pool,
    unpack_scalar_list,
)
from pgdorm.runtime._pool._listener import _ListenContext
from pgdorm.runtime._pool._pool_ddl import make_after_connect_adapter, normalize_search_path_arg
from pgdorm.runtime._pool._scoped import _MISSING, ScopedReadPool
from pgdorm.runtime._primitives import (
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgKeyValue,
    PgWireError,
    PoolConfig,
    PoolEngine,
    PoolStats,
    TelemetryHook,
    Trace,
    TxOptions,
    extract_scalar_row,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
    translate_wire_error,
    validate_positive_int,
)


class ReadPool:
    """Read-only async PostgreSQL connection pool enforcing `BEGIN READ ONLY`."""

    __slots__ = ("_engine", "_owns_pool", "_pool_mode", "_search_path")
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
    ) -> Self:
        inst = cls.__new__(cls)
        inst._engine = engine
        inst._search_path = search_path
        inst._pool_mode = pool_mode
        inst._owns_pool = owns_pool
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
        return cls._from_engine(engine, search_path=sp_str, pool_mode=mode, owns_pool=True)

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

    def compile(self, stmt: object) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def _compile(self, stmt: object) -> CompiledQuery:
        return self.compile(stmt)

    def as_role(
        self,
        role: Role,
        *,
        local_settings: Mapping[object, object] | None = None,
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

    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return hydrate_result(res, stmt)  # ty: ignore[invalid-explicit-return]

    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )  # ty: ignore[invalid-explicit-return]

    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=True)
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )  # ty: ignore[invalid-explicit-return]

    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...

    @overload
    async def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> T: ...

    @overload
    async def scalar(self, stmt: ReadQuery[object]) -> object: ...

    async def scalar(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))  # ty: ignore[invalid-argument-type]

    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...

    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...

    @overload
    async def scalar_or_none(self, stmt: ReadQuery[object]) -> object: ...

    async def scalar_or_none(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)  # ty: ignore[invalid-argument-type]
        return None if row is None else extract_scalar_row(row)

    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...

    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...

    @overload
    async def scalars(self, stmt: ReadQuery[object]) -> list[object]: ...

    async def scalars(self, stmt: object) -> list[object]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))  # ty: ignore[invalid-argument-type]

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
        tbl, _, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await run_pool_query(self._engine, tbl, compiled, read_only=self._read_only_pool)
        rows = hydrate_rows(res.raw_rows, res.columns, target=tbl)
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
        return bool(extract_scalar_row(hydrate_rows(res.raw_rows, res.columns)[0]))

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        return stream_from_pool(
            self._engine, stmt, compiled, batch_size=batch_size, read_only=self._read_only_pool
        )  # ty: ignore[invalid-explicit-return]

    async def explain(
        self,
        stmt: ReadQuery[object],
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
            role = options.role if isinstance(options.role, Role) else None
            prepared = prepare_tx_settings(options.local_settings, role=role)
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

    @overload
    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...

    @overload
    def listen[P](
        self,
        channel: str,
        *extra_channels: str,
        into: type[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...

    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[str]: ...

    def listen(
        self,
        channel: str | Channel[object],
        *extra_channels: str,
        into: type[object] | None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[object]:
        return _ListenContext(
            self._engine,
            channel,
            extra_channels,
            into=into,
            auto_reconnect=auto_reconnect,
        )
