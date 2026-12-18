from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import TracebackType
from typing import ClassVar, Literal, overload

from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.enums import IsolationLevel, JsonMode, PoolMode
from pgdorm.model import NoResultError, Role
from pgdorm.query import Executable, HydrationTarget, ReadQuery, func, select_expr
from pgdorm.runtime._executors import (
    RowStream,
    _probe_compiled,
    _ReadExecutor,
    _run_with_probe,
    _WriteExecutor,
)
from pgdorm.runtime._pipeline import Pipeline, ReadPipeline
from pgdorm.runtime._trace import _ACTIVE_TRACES, ExplainPlan, Trace
from pgdorm.runtime._tx import (
    LocalSettings,
    ReadTransaction,
    Transaction,
    _normalize_local_settings,
    _NormalizedSettings,
    _TxContext,
    prepare_tx_settings,
)
lazy from pgdorm.runtime._listen import NotifyPayload, encode_notify_payload


def _merge_scoped_settings(
    base: tuple[tuple[str, str], ...],
    extra: LocalSettings | None,
) -> _NormalizedSettings:
    if extra is None:
        return _NormalizedSettings(base)
    extra_pairs = _normalize_local_settings(extra)
    if not extra_pairs:
        return _NormalizedSettings(base)
    for key, _ in extra_pairs:
        if key.strip().lower() == "role":
            raise ValueError(
                "Cannot override 'role' inside a role-scoped pool view; "
                "call pool.as_role(...) on the root Pool instead."
            )
    merged: dict[str, tuple[str, str]] = {k.lower(): (k, v) for k, v in base}
    for key, val in extra_pairs:
        merged[key.lower()] = (key, val)
    return _NormalizedSettings(tuple(merged.values()))


class _ScopedPipelineContext[P: ReadPipeline](AbstractAsyncContextManager[P]):
    """Slotted 1-RTT pipeline CM executing inside a role-scoped transaction."""

    __slots__ = (
        "_base_settings",
        "_pipe",
        "_pipe_cls",
        "_pool_mode",
        "_read_only",
        "_rust_pool",
        "_rust_tx",
        "_search_path",
    )

    def __init__(
        self,
        rust_pool: RustPool,
        pipe_cls: type[P],
        *,
        base_settings: tuple[tuple[str, str], ...],
        search_path: str | None,
        pool_mode: PoolMode,
        read_only: bool,
    ) -> None:
        self._rust_pool = rust_pool
        self._pipe_cls = pipe_cls
        self._base_settings = base_settings
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._read_only = read_only
        self._rust_tx: RustTx | None = None
        self._pipe: P | None = None

    async def __aenter__(self) -> P:
        rust_tx = await self._rust_pool.begin(
            read_only=self._read_only,
            local_settings=list(self._base_settings),
        )
        pipe = self._pipe_cls(
            rust_tx,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            commit=True,
            active_role=next(
                (val for key, val in self._base_settings if key.strip().lower() == "role"),
                None,
            ),
        )
        self._rust_tx = rust_tx
        self._pipe = pipe
        return pipe

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        rust_tx = self._rust_tx
        pipe = self._pipe
        assert rust_tx is not None
        assert pipe is not None
        if exc_type is None:
            try:
                await pipe._finish()
            except BaseException:
                await rust_tx.rollback()
                raise
        else:
            await rust_tx.rollback()


class ScopedReadPool(_ReadExecutor):
    """Zero-cost, PgBouncer-safe read-only pool view bound to a declarative `pg.Role`."""

    __slots__ = ("_base_settings", "_pool_mode", "_role", "_rust", "_search_path")
    _read_only_wrap: ClassVar[bool] = True

    def __init__(
        self,
        rust_pool: RustPool,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
    ) -> None:
        prepared = prepare_tx_settings(local_settings, role=role)
        assert prepared is not None
        self._rust: RustPool = rust_pool
        self._role = role
        self._base_settings: tuple[tuple[str, str], ...] = prepared.pairs
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode

    @property
    def role(self) -> Role:
        return self._role

    @property
    def _active_role(self) -> str:
        return self._role.name

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def local_settings(self) -> frozendict[str, str]:
        return frozendict(self._base_settings)

    async def _run_scoped_pipeline(
        self,
        compiled: RustCompiledQuery,
        *,
        hydrate_cls: HydrationTarget,
    ) -> tuple[Sequence[object], int]:
        # Fuses lazy BEGIN + set_config('role', ..., true) + local_settings + query + COMMIT.
        rust_tx = await self._rust.begin(
            read_only=self._read_only_wrap,
            local_settings=list(self._base_settings),
        )
        try:
            results = await rust_tx.execute_pipeline(
                [compiled], commit=True, hydrate_classes=[hydrate_cls]
            )
        except BaseException:
            await rust_tx.rollback()
            raise
        return results[0]

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> Sequence[object]:
        rows, _ = await self._run_scoped_pipeline(compiled, hydrate_cls=hydrate_cls)
        return rows

    def _open_scoped_tx(self) -> AbstractAsyncContextManager[ReadTransaction]:
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            isolation=None,
            read_only=self._read_only_wrap,
            deferrable=False,
            local_settings=_NormalizedSettings(self._base_settings),
        )

    async def _run_read_json(
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        async with self._open_scoped_tx() as tx:
            return await tx._rust.execute_json(compiled, single_object, server_mode)

    async def _exec_json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        try:
            return await self._exec_json(stmt, single_object=True, mode=mode)
        except NoResultError:
            return None

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    def _stream_compiled[RetT](
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: HydrationTarget,
        on_open: Callable[[], None] | None = None,
    ) -> RowStream[RetT]:
        tx_box: list[RustTx] = []

        async def _open() -> RustRowStream:
            rust_tx = await self._rust.begin(
                read_only=True,
                local_settings=list(self._base_settings),
            )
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

    def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        merged = _merge_scoped_settings(self._base_settings, local_settings)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            isolation=isolation,
            read_only=True,
            deferrable=deferrable,
            local_settings=merged,
        )

    def pipeline(self) -> AbstractAsyncContextManager[ReadPipeline]:
        return _ScopedPipelineContext(
            self._rust,
            ReadPipeline,
            base_settings=self._base_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=True,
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
    ) -> ExplainPlan:
        if generic_plan and analyze:
            raise ValueError("explain() cannot combine generic_plan=True with analyze=True")
        merged = _merge_scoped_settings(self._base_settings, local_settings)
        compiled = self._compile(stmt)
        rust_tx = await self._rust.begin(
            read_only=self._read_only_wrap,
            local_settings=list(merged.pairs),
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
    ) -> ExplainPlan:
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
            local_settings=local_settings,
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


class ScopedPool(_WriteExecutor, ScopedReadPool):
    """Zero-cost, PgBouncer-safe read-write pool view bound to a declarative `pg.Role`."""

    __slots__ = ()
    _read_only_wrap: ClassVar[bool] = False

    def read_only(self) -> ScopedReadPool:
        """Return a narrowed read-only scoped view sharing this role and local settings."""
        return ScopedReadPool(
            self._rust,
            self._role,
            local_settings=_NormalizedSettings(self._base_settings[1:]),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._role.name,
        )
        _, rows_affected = await _run_with_probe(
            self._rust,
            pending,
            self._run_scoped_pipeline(compiled, hydrate_cls=None),
            rows_affected=lambda res: res[1],
        )
        return rows_affected

    async def notify(self, channel: str, payload: NotifyPayload = "") -> None:
        encoded = encode_notify_payload(payload)
        compiled = self._compile(select_expr(func("pg_notify", channel, encoded)))
        await self._run_scoped_pipeline(compiled, hydrate_cls=None)

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return _ScopedPipelineContext(
            self._rust,
            Pipeline,
            base_settings=self._base_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=False,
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
    ) -> ExplainPlan:
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
            local_settings=local_settings,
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
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        merged = _merge_scoped_settings(self._base_settings, local_settings)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=merged,
            max_savepoints=max_savepoints,
        )
