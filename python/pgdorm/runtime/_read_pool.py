import math
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import ClassVar, Self

from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustSession,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.enums import IsolationLevel, PoolMode, _require_enum
from pgdorm.model import Role
from pgdorm.query import Executable, HydrationTarget, ReadQuery
from pgdorm.runtime._executors import RowStream, _ReadExecutor
from pgdorm.runtime._pipeline import ReadPipeline
from pgdorm.runtime._scoped import ScopedReadPool
from pgdorm.runtime._trace import _ACTIVE_TRACES, ExplainPlan, Trace, wire_flush_from_raw
from pgdorm.runtime._tx import (
    Connection,
    LocalSettings,
    ReadTransaction,
    _PipelineContext,
    _TxContext,
    prepare_tx_settings,
)
lazy from pgdorm.runtime._trace import PoolStats, TelemetryHook


def _require_int_min(value: int | None, name: str, *, minimum: int) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")


def _require_pos_float(value: float | None, name: str) -> None:
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")


@dataclass(frozen=True, kw_only=True, slots=True)
class PoolConfig:
    """Connection-lifecycle and tuning options passed via `Pool.connect(..., config=...)`."""

    acquire_timeout: float | None = 30.0
    max_waiting: int | None = None
    max_queries: int | None = None
    max_lifetime: float | None = None
    idle_timeout: float | None = None
    test_before_acquire: bool = False
    prepare_threshold: int = 1
    application_name: str | None = None
    after_connect: Callable[[Connection], Awaitable[None]] | None = None
    password: str | Callable[[], str | Awaitable[str]] | None = None
    oauth_token: str | Callable[[], str | Awaitable[str]] | None = None

    def __post_init__(self) -> None:
        _require_int_min(self.prepare_threshold, "prepare_threshold", minimum=1)
        _require_int_min(self.max_waiting, "max_waiting", minimum=0)
        _require_int_min(self.max_queries, "max_queries", minimum=1)
        _require_pos_float(self.acquire_timeout, "acquire_timeout")
        _require_pos_float(self.max_lifetime, "max_lifetime")
        _require_pos_float(self.idle_timeout, "idle_timeout")


@dataclass(frozen=True, kw_only=True, slots=True)
class ConnectSpec:
    dsn: str
    max_size: int = 8
    search_path: str | Sequence[str] | None = None
    pool_mode: PoolMode = PoolMode.DIRECT
    prepared_statements: bool = True
    prepare_threshold: int = 1
    acquire_timeout: float | None = 30.0
    max_waiting: int | None = None
    max_queries: int | None = None
    max_lifetime: float | None = None
    idle_timeout: float | None = None
    test_before_acquire: bool = False
    application_name: str | None = None
    after_connect: Callable[[RustSession], Awaitable[None]] | None = None
    password: str | Callable[[], str | Awaitable[str]] | None = None
    oauth_token: str | Callable[[], str | Awaitable[str]] | None = None


class ReadPool(_ReadExecutor):
    """Read-only pool enforcing `BEGIN READ ONLY` at runtime and rejecting writes statically."""

    __slots__ = ("__weakref__", "_owns_pool", "_pool_mode", "_rust", "_search_path")
    _read_only_wrap: ClassVar[bool] = True

    def __init__(
        self,
        rust_pool: RustPool,
        search_path: str | None = None,
        *,
        pool_mode: PoolMode = PoolMode.DIRECT,
        owns_pool: bool = True,
    ) -> None:
        if isinstance(rust_pool, str):
            cls_name = type(self).__name__
            raise TypeError(
                f"Use `await pg.{cls_name}.connect(dsn)` to open a {cls_name} "
                f"instead of calling {cls_name}(dsn) directly."
            )
        if not isinstance(rust_pool, RustPool):
            cls_name = type(self).__name__
            raise TypeError(
                f"{cls_name}() cannot be constructed directly from {type(rust_pool).__name__}; "
                f"use `await pg.{cls_name}.connect(dsn)`."
            )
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
        telemetry: TelemetryHook | None = None,
        config: PoolConfig | None = None,
    ) -> Self:
        _require_enum(pool_mode, PoolMode, param="pool_mode")
        if isinstance(max_size, bool) or max_size <= 0:
            raise ValueError(f"max_size must be >= 1, got {max_size}")
        cfg = PoolConfig() if config is None else config
        if pool_mode is PoolMode.TRANSACTION and cfg.after_connect is not None:
            raise ValueError(
                "after_connect is incompatible with pool_mode=PoolMode.TRANSACTION "
                "(session state leaks across pooled transactions); "
                "use transaction(local_settings=...) instead."
            )
        if isinstance(search_path, str):
            default_schema: str | None = search_path
            wire_search_path: str | list[str] | None = search_path
        else:
            schemas = list(search_path or ())
            default_schema = schemas[0] if len(schemas) == 1 else None
            wire_search_path = schemas or None
        wrapped_hook: Callable[[RustSession], Awaitable[None]] | None = None
        if cfg.after_connect is not None:
            user_cb = cfg.after_connect

            async def _run_after_connect(rust_sess: RustSession) -> None:
                await user_cb(Connection(rust_sess, search_path=default_schema))

            wrapped_hook = _run_after_connect
        spec = ConnectSpec(
            dsn=dsn,
            max_size=max_size,
            search_path=wire_search_path,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
            prepare_threshold=cfg.prepare_threshold,
            acquire_timeout=cfg.acquire_timeout,
            max_waiting=cfg.max_waiting,
            max_queries=cfg.max_queries,
            max_lifetime=cfg.max_lifetime,
            idle_timeout=cfg.idle_timeout,
            test_before_acquire=cfg.test_before_acquire,
            application_name=cfg.application_name,
            after_connect=wrapped_hook,
            password=cfg.password,
            oauth_token=cfg.oauth_token,
        )
        rust_pool = await RustPool.connect(spec)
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
                [compiled], commit=True, hydrate_classes=[hydrate_cls]
            )
        except BaseException:
            await rust_tx.rollback()
            raise
        return results[0][0]

    async def _run_read_json(
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        if not self._read_only_wrap:
            return await self._rust.execute_json(
                compiled, single_object=single_object, server_mode=server_mode
            )
        rust_tx = await self._rust.begin(read_only=True)
        try:
            return await rust_tx.execute_json(
                compiled, single_object=single_object, server_mode=server_mode, commit=True
            )
        except BaseException:
            await rust_tx.rollback()
            raise

    def _stream_compiled[RetT](
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: HydrationTarget,
        on_open: Callable[[], None] | None = None,
    ) -> RowStream[RetT]:
        if not self._read_only_wrap:
            return _ReadExecutor._stream_compiled(
                self, compiled, batch_size=batch_size, hydrate_cls=hydrate_cls, on_open=on_open
            )
        tx_box: list[RustTx] = []

        async def _open() -> RustRowStream:
            rust_tx = await self._rust.begin(read_only=True)
            tx_box.append(rust_tx)
            stream = await rust_tx.open_stream(
                compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
            )
            if on_open is not None:
                on_open()
            return stream

        async def _close() -> None:
            if tx_box:
                await tx_box.pop().rollback()

        return RowStream(_open, on_close=_close)

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._rust.set_telemetry_callback(
            None if hook is None else (lambda raw: hook.on_flush(wire_flush_from_raw(raw)))
        )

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

    def pipeline(self) -> AbstractAsyncContextManager[ReadPipeline]:
        return _PipelineContext(
            ReadPipeline(
                self._rust,
                search_path=self._search_path,
                pool_mode=self._pool_mode,
                read_only_wrap=self._read_only_wrap,
            )
        )

    async def _exec_explain(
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
        if generic_plan and analyze:
            raise ValueError("explain() cannot combine generic_plan=True with analyze=True")
        prepared = prepare_tx_settings(local_settings, role=role)
        compiled = self._compile(stmt)
        if self._read_only_wrap and not isinstance(stmt, ReadQuery):
            rust_tx = await self._rust.begin(read_only=True)
            try:
                await rust_tx.execute_compiled(compiled)
            finally:
                await rust_tx.rollback()
        if prepared is not None:
            rust_tx = await self._rust.begin(
                read_only=self._read_only_wrap,
                local_settings=list(prepared.pairs),
            )
            try:
                raw_json = await rust_tx.explain_compiled(
                    compiled,
                    disable_seqscan=disable_seqscan,
                    analyze=analyze,
                    buffers=buffers,
                    generic_plan=generic_plan,
                )
            finally:
                await rust_tx.rollback()
        else:
            raw_json = await self._rust.explain_compiled(
                compiled,
                disable_seqscan=disable_seqscan,
                analyze=analyze,
                buffers=buffers,
                generic_plan=generic_plan,
            )
        return ExplainPlan(compiled.sql, raw_json)

    async def explain(
        self,
        stmt: ReadQuery[object],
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

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedReadPool:
        """Return a zero-cost, PgBouncer-safe read-only pool view scoped to `role`."""
        return ScopedReadPool(
            self._rust,
            role,
            local_settings=local_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        prepared = prepare_tx_settings(local_settings, role=role)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            isolation=isolation,
            read_only=True,
            deferrable=deferrable,
            local_settings=prepared,
        )

    @asynccontextmanager
    async def trace(self) -> AsyncGenerator[Trace]:
        recorder = RustTraceRecorder(self._rust)
        tr = Trace(recorder)
        token = _ACTIVE_TRACES.set((*_ACTIVE_TRACES.get(), recorder))
        try:
            yield tr
        finally:
            _ACTIVE_TRACES.reset(token)
            tr._finalize()
