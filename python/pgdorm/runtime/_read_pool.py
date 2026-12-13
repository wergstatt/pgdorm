from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import ClassVar, Self

from pgdorm._pgdorm import (
    ArrowStream,
    RustArrowCopyStream,
    RustCompiledQuery,
    RustPgType,
    RustPool,
    RustRowStream,
    RustSession,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.enums import IsolationLevel, PoolMode, _require_enum
from pgdorm.model import Table
from pgdorm.query import Executable, HydrationTarget, ReadQuery, Select
from pgdorm.runtime._executors import RowStream, _ArrowCopyStream, _ReadExecutor
from pgdorm.runtime._pipeline import PipeHandle, Pipeline
from pgdorm.runtime._split import (
    SplitRelationProto,
    SplitResult,
    build_child_queries,
    group_split_children,
)
from pgdorm.runtime._trace import ExplainPlan, Trace, wire_flush_from_raw
from pgdorm.runtime._tx import Connection, ReadTransaction, _PipelineContext, _TxContext
lazy from pgdorm.runtime._trace import PoolStats, TelemetryHook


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
        _require_enum(pool_mode, PoolMode, param="pool_mode")
        self._rust: RustPool = rust_pool
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode
        self._owns_pool = owns_pool

    @classmethod
    async def connect(  # noqa: PLR0913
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
        if max_size <= 0:
            raise ValueError(f"max_size must be >= 1, got {max_size}")
        if prepare_threshold <= 0:
            raise ValueError(f"prepare_threshold must be >= 1, got {prepare_threshold}")
        if pool_mode is PoolMode.TRANSACTION and after_connect is not None:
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
        if after_connect is not None:
            user_cb = after_connect

            async def _run_after_connect(rust_sess: RustSession) -> None:
                await user_cb(Connection(rust_sess, search_path=default_schema))

            wrapped_hook = _run_after_connect
        spec = ConnectSpec(
            dsn=dsn,
            max_size=max_size,
            search_path=wire_search_path,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
            prepare_threshold=prepare_threshold,
            acquire_timeout=acquire_timeout,
            max_waiting=max_waiting,
            max_queries=max_queries,
            max_lifetime=max_lifetime,
            idle_timeout=idle_timeout,
            test_before_acquire=test_before_acquire,
            application_name=application_name,
            after_connect=wrapped_hook,
            password=password,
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

    async def _run_in_ro[R](self, fn: Callable[[RustPool | RustTx], Awaitable[R]]) -> R:
        if not self._read_only_wrap:
            return await fn(self._rust)
        async with self.read_transaction() as tx:
            return await fn(tx._rust)

    async def _run_read_json(
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        return await self._run_in_ro(lambda r: r.execute_json(compiled, single_object, server_mode))

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        return await self._run_in_ro(lambda r: r.execute_arrow(compiled))

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> ArrowStream:
        return await self._run_in_ro(
            lambda r: r.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)
        )

    def _open_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> _ArrowCopyStream:
        if not self._read_only_wrap:
            return _ReadExecutor._open_copy_to_arrow(
                self, copy_sql, col_specs, batch_size=batch_size
            )
        tx_box: list[RustTx] = []

        async def _open() -> RustArrowCopyStream:
            rust_tx = await self._rust.begin(read_only=True)
            tx_box.append(rust_tx)
            return await rust_tx.open_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

        async def _close() -> None:
            if tx_box:
                await tx_box.pop().rollback()

        return _ArrowCopyStream(_open, on_close=_close)

    async def _run_nested_json(
        self,
        parent: RustCompiledQuery,
        child: RustCompiledQuery,
        on: tuple[str, str],
        alias: str,
        omit_child_fk: bool,
    ) -> bytes:
        return await self._run_in_ro(
            lambda r: r.execute_nested_json(parent, child, on, alias, omit_child_fk)
        )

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

    async def explain(
        self,
        stmt: Executable[object],
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
        generic_plan: bool = False,
    ) -> ExplainPlan:
        if generic_plan and analyze:
            raise ValueError("explain() cannot combine generic_plan=True with analyze=True")
        compiled = self._compile(stmt)
        if self._read_only_wrap and not isinstance(stmt, ReadQuery):
            rust_tx = await self._rust.begin(read_only=True)
            try:
                await rust_tx.execute_compiled(compiled)
            finally:
                await rust_tx.rollback()
        raw_json = await self._rust.explain_compiled(
            compiled,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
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
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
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
                return SplitResult(parents=tuple(parents), children={r.name: {} for r in relations})
            handles: list[tuple[SplitRelationProto, PipeHandle[Table]]] = []
            async with _PipelineContext(
                Pipeline(
                    rust_tx, search_path=self._search_path, pool_mode=self._pool_mode, commit=True
                )
            ) as pipe:
                handles = [(rel, pipe.add(q)) for rel, q in build_child_queries(parents, relations)]
            grouped = group_split_children(
                parents, [(rel, h.all()) for rel, h in handles], dedup=dedup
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
