from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from types import TracebackType
from typing import ClassVar, Literal, overload

from pgdorm._compat import frozendict
from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustTx,
)
from pgdorm.enums import PoolMode
from pgdorm.model import ColBase, Role, Table
from pgdorm.query import Executable, HydrationTarget, ReadQuery, func, select_expr
from pgdorm.query._internal import prepare_copy_in
from pgdorm.runtime._exec._exec_helpers import (
    RowStream,
    _probe_compiled,
    _run_with_probe,
    open_ro_tx_stream,
    run_ro_pipeline_one,
)
from pgdorm.runtime._exec._pipeline import Pipeline
from pgdorm.runtime._exec._pipeline_read import ReadPipeline
from pgdorm.runtime._exec._read_executor import _ReadExecutor
from pgdorm.runtime._exec._retry import _DEFAULT_RETRY, RetryPolicy, run_retry_transaction
from pgdorm.runtime._exec._tx import (
    ReadTransaction,
    Transaction,
    _TxContext,
)
from pgdorm.runtime._exec._tx_settings import (
    _DEFAULT_EXPLAIN_OPTIONS,
    ExplainOptions,
    LocalSettings,
    TxOptions,
    _NormalizedSettings,
    extract_active_role,
    merge_scoped_settings,
    prepare_scoped_tx_options,
    prepare_tx_settings,
    run_explain_compiled,
)
from pgdorm.runtime._exec._write_executor import _WriteExecutor, reject_temp_drop_copy_outside_tx
from pgdorm.runtime._primitives import (
    Channel,
    ExplainPlan,
    NotifyPayload,
    Trace,
    resolve_notify,
    trace_context,
)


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
            active_role=extract_active_role(self._base_settings),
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

    def __repr__(self) -> str:
        return f"<{type(self).__name__} role={self._role.name!r} {self._rust.debug_summary()}>"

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
        return await run_ro_pipeline_one(
            self._rust,
            compiled,
            hydrate_cls=hydrate_cls,
            read_only=self._read_only_wrap,
            local_settings=list(self._base_settings),
        )

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> Sequence[object]:
        rows, _ = await self._run_scoped_pipeline(compiled, hydrate_cls=hydrate_cls)
        return rows

    async def _run_read_json(
        self,
        compiled: RustCompiledQuery,
        *,
        single_object: bool,
        server_mode: bool = False,
        hydrate_cls: HydrationTarget = None,
    ) -> bytes:
        rust_tx = await self._rust.begin(
            read_only=self._read_only_wrap,
            local_settings=list(self._base_settings),
        )
        try:
            return await rust_tx.execute_json(
                compiled,
                single_object=single_object,
                server_mode=server_mode,
                commit=True,
                hydrate_cls=hydrate_cls,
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
        return open_ro_tx_stream(
            self._rust,
            compiled,
            batch_size=batch_size,
            hydrate_cls=hydrate_cls,
            local_settings=list(self._base_settings),
            on_open=on_open,
        )

    def read_transaction(
        self,
        options: TxOptions | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        tx_opts = prepare_scoped_tx_options(self._base_settings, options, force_read_only=True)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=tx_opts,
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
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        if not isinstance(options, ExplainOptions):
            raise TypeError(
                f"explain(options=...) expects an ExplainOptions instance, "
                f"got {type(options).__name__}"
            )
        if options.role is not None:
            raise ValueError(
                "Cannot override 'role' inside a role-scoped pool view; "
                "call pool.as_role(...) on the root Pool instead."
            )
        merged = merge_scoped_settings(self._base_settings, options.local_settings)
        compiled = self._compile(stmt)
        rust_tx = await self._rust.begin(
            read_only=self._read_only_wrap,
            local_settings=list(merged.pairs),
        )
        try:
            return await run_explain_compiled(rust_tx, compiled, options)
        finally:
            await rust_tx.rollback()

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options)

    def trace(self) -> AbstractAsyncContextManager[Trace]:
        return trace_context(self._rust)


class ScopedPool(_WriteExecutor, ScopedReadPool):
    """Zero-cost, PgBouncer-safe read-write pool view bound to a declarative `pg.Role`."""

    __slots__ = ()
    _read_only_wrap: ClassVar[bool] = False

    def _atomic_write_tx(self) -> AbstractAsyncContextManager[_WriteExecutor]:
        return self.transaction(read_only=False)

    def read_only(self) -> ScopedReadPool:
        """Return a narrowed read-only scoped view sharing this role and local settings."""
        non_role = tuple(pair for pair in self._base_settings if pair[0].strip().lower() != "role")
        return ScopedReadPool(
            self._rust,
            self._role,
            local_settings=_NormalizedSettings(non_role),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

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

    @overload
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    @overload
    async def notify[T](self, channel: Channel[T], payload: T) -> None: ...

    async def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        ch_name, encoded = resolve_notify(channel, payload)
        compiled = self._compile(select_expr(func("pg_notify", ch_name, encoded)))
        await self._run_scoped_pipeline(compiled, hydrate_cls=None)

    async def _exec_copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> int:
        reject_temp_drop_copy_outside_tx(table)
        payload = prepare_copy_in(
            table,
            rows,
            by_name=by_name,
            exclude=exclude,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )
        if payload is None:
            return 0
        rust_tx = await self._rust.begin(read_only=False, local_settings=list(self._base_settings))
        try:
            count = await rust_tx.copy_in(
                payload.schema,
                payload.table,
                payload.columns,
                payload.column_types,
                payload.column_arrays,
            )
            await rust_tx.commit()
        except BaseException:
            await rust_tx.rollback()
            raise
        return count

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
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options)

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] = False,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool = False,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        tx_opts = prepare_scoped_tx_options(self._base_settings, options, read_only=read_only)
        return _TxContext(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=tx_opts,
        )

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[True],
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[False] = False,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]] | Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: bool = False,
    ) -> R:
        return await run_retry_transaction(
            lambda: self.transaction(options, read_only=read_only), fn, retry=retry
        )
