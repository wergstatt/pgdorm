"""1-RTT read-only pipeline (`ReadPipeline`) with wavefront support and SQL coverage hooks."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self, overload

from pgdorm.enums import PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, OptimisticLockError, Table
from pgdorm.query import CompiledQuery, Executable, ReadQuery, Select, select_expr
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._exec._compile_wire import (
    TxEnvelope,
    compiled_to_wire,
)
from pgdorm.runtime._exec._exec_helpers import (
    OnCommitCb,
    await_shielded_commit_task,
    extract_query_error_context,
)
from pgdorm.runtime._exec._runner import active_runner
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    PgConnection,
    PgKeyValue,
    PipeHandle,
    PoolEngine,
    QueryErrorContext,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
    table_row_factory_for_target,
)

_MISSING = MISSING_ARG


class _ResolvableHandle(Protocol):
    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None: ...


class _ConflictProbeHandle:
    """Paired 1-RTT EXISTS probe that distinguishes 409 conflict vs 404 missing row."""

    __slots__ = ("_conflict_msg", "_write_handle")

    def __init__(self, write_handle: PipeHandle[object], conflict_msg: str) -> None:
        self._write_handle = write_handle
        self._conflict_msg = conflict_msg

    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None:
        _ = rows_affected
        if (
            self._write_handle._rows_affected == 0
            and not self._write_handle._rows
            and rows
            and bool(extract_scalar_row(rows[0]))
        ):
            raise OptimisticLockError(self._conflict_msg)


class _PipelineTxProto(Protocol):
    _aborted: bool
    _local_settings: list[tuple[str, str]]
    _on_commit_cbs: list[OnCommitCb]
    _op_lock: asyncio.Lock
    _pending_temp_tables: set[str]
    _tx_temp_tables: set[str]

    @property
    def _begun(self) -> bool: ...
    @property
    def _conn(self) -> PgConnection: ...
    def _require_open(self) -> None: ...
    async def _drain_active_stream(self) -> None: ...
    async def _drain_active_stream_unlocked(self) -> None: ...
    def _build_begin_prefix(self) -> list[WireStmt]: ...
    def _guarded[T](
        self,
        work: Awaitable[T],
        *,
        enforce_deadline: bool = True,
        commit: bool = False,
    ) -> Awaitable[T]: ...
    def _mark_committed_empty(self) -> None: ...
    def _finish_fused_commit(self) -> Awaitable[None]: ...
    def _run_on_commit_callbacks(self) -> Awaitable[None]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _QueuedOp:
    stmt: Executable[object] | None
    compiled: CompiledQuery
    handle: _ResolvableHandle | None
    wire: WireStmt
    target: object = None


def _lazy_error_ctx(item: object, shape_hash: int | None) -> QueryErrorContext:
    eff = item if isinstance(item, Executable) else None
    return extract_query_error_context(eff, shape_hash=shape_hash)


def _resolve_handles(ops: list[_QueuedOp], results: list[WireStmtResult]) -> None:
    for op, res in zip(ops, results, strict=True):
        if op.handle is None:
            continue
        rows = hydrate_rows(res.rows, res.columns, target=op.target)
        op.handle._resolve(rows, res.rows_affected)


class ReadPipeline:
    """1-RTT read-only pipeline fusing statements (and optional BEGIN READ ONLY / COMMIT)."""

    __slots__ = (
        "_commit",
        "_engine",
        "_entries",
        "_has_stage",
        "_local_settings",
        "_pending_tx_delete_temps",
        "_pending_tx_temps",
        "_pool_mode",
        "_read_only",
        "_search_path",
        "_standalone_temps",
        "_tx",
        "_waves",
    )

    def __init__(
        self,
        engine: PoolEngine,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.SESSION,
        tx: _PipelineTxProto | None = None,
        commit: bool = False,
        read_only: bool = True,
        local_settings: Sequence[tuple[str, str]] = (),
    ) -> None:
        self._engine = engine
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._tx = tx
        self._commit = commit
        self._read_only = read_only
        self._local_settings = tuple(local_settings)
        self._entries: list[_QueuedOp] = []
        self._waves: list[Callable[[Self], None]] = []
        self._has_stage = False
        self._standalone_temps: set[str] = set()
        self._pending_tx_temps: set[str] = set()
        self._pending_tx_delete_temps: set[str] = set()

    @property
    def _owner_tx(self) -> object:
        return self._tx

    async def __aenter__(self) -> Self:
        if self._tx is not None:
            self._tx._require_open()
            await self._tx._drain_active_stream()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self._entries.clear()
            self._waves.clear()
            self._pending_tx_temps.clear()
            self._pending_tx_delete_temps.clear()
            return
        await self._flush_all_waves(final_commit=self._commit)

    def _enqueue_for[T](
        self,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        handle: PipeHandle[T],
        *,
        with_handle: bool = True,
        optimistic_lock_msg: str | None = None,
    ) -> PipeHandle[T]:
        handle._bind_meta(
            tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            optimistic_lock_msg=optimistic_lock_msg,
            ctx_fn=_lazy_error_ctx,
            ctx_item=stmt,
        )
        target = hydration_target(stmt) if (with_handle and stmt is not None) else None
        rf = table_row_factory_for_target(target) if target is not None else None
        wire = compiled_to_wire(compiled, row_factory_builder=rf, engine=self._engine)
        self._entries.append(
            _QueuedOp(
                stmt=stmt,
                compiled=compiled,
                handle=handle if with_handle else None,
                wire=wire,
                target=target,
            )
        )
        return handle

    def _enqueue_conflict_probe(
        self,
        write_handle: PipeHandle[object],
        exists_stmt: Select[tuple[bool]],
        conflict_msg: str,
    ) -> None:
        compiled = compile_statement(exists_stmt, search_path=self._search_path)
        self._entries.append(
            _QueuedOp(
                stmt=exists_stmt,
                compiled=compiled,
                handle=_ConflictProbeHandle(write_handle, conflict_msg),
                wire=compiled_to_wire(compiled),
            )
        )

    def _enqueue(
        self,
        stmt: Executable[object] | None,
        compiled: CompiledQuery,
        *,
        unwrap_scalar: bool = False,
        with_handle: bool = True,
        optimistic_lock_msg: str | None = None,
    ) -> PipeHandle[object]:
        return self._enqueue_for(
            stmt,
            compiled,
            PipeHandle[object](unwrap_scalar=unwrap_scalar),
            with_handle=with_handle,
            optimistic_lock_msg=optimistic_lock_msg,
        )

    def add[T](self, stmt: ReadQuery[T]) -> PipeHandle[T]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue_for(stmt, compiled, PipeHandle[T]())

    @overload
    def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> PipeHandle[T]: ...
    @overload
    def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> PipeHandle[T]: ...
    def get(self, target: object, pk_value: object) -> PipeHandle[object]:
        _, stmt, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        return self._enqueue(stmt, compiled)

    @overload
    def exists(self, target: Select[object]) -> PipeHandle[bool]: ...
    @overload
    def exists(self, target: type[Table], pk_value: PgKeyValue) -> PipeHandle[bool]: ...
    @overload
    def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> PipeHandle[bool]: ...
    @overload
    def exists[V](self, target: Col[V], pk_value: V) -> PipeHandle[bool]: ...
    def exists(self, target: object, value: object = _MISSING) -> PipeHandle[bool]:
        stmt, compiled = prepare_exists_query(
            target,
            None if value is _MISSING else value,
            has_value=(value is not _MISSING),
            search_path=self._search_path,
        )
        return self._enqueue_for(stmt, compiled, PipeHandle[bool](unwrap_scalar=True))

    def scalar[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> PipeHandle[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        compiled = compile_statement(q, search_path=self._search_path)
        return self._enqueue_for(q, compiled, PipeHandle[V](unwrap_scalar=True))

    def wave(self, fn: Callable[[Self], None]) -> Callable[[Self], None]:
        self._waves.append(fn)
        return fn

    async def flush(self) -> None:
        await self._flush_all_waves(final_commit=False)

    async def _flush_all_waves(self, *, final_commit: bool) -> None:
        while True:
            has_more_waves = bool(self._waves)
            do_commit = final_commit and not has_more_waves
            await self._flush_once(do_commit=do_commit)
            if not self._waves:
                return
            next_wave = self._waves.pop(0)
            next_wave(self)

    async def _flush_once(self, *, do_commit: bool) -> None:
        ops = self._entries
        self._entries = []
        if not ops and not do_commit:
            return
        if self._tx is not None:
            await self._flush_in_tx(ops, do_commit=do_commit)
            return
        await self._flush_standalone(ops)

    def _commit_pending_tx_temps(self, tx: _PipelineTxProto) -> None:
        if self._pending_tx_temps:
            tx._tx_temp_tables.update(self._pending_tx_temps)
            self._pending_tx_temps.clear()
        if self._pending_tx_delete_temps:
            tx._pending_temp_tables.update(self._pending_tx_delete_temps)
            self._pending_tx_delete_temps.clear()

    def _clear_pending_tx_temps(self) -> None:
        self._pending_tx_temps.clear()
        self._pending_tx_delete_temps.clear()

    async def _exec_in_tx_ops(
        self, tx: _PipelineTxProto, ops: list[_QueuedOp], *, do_commit: bool
    ) -> bool:
        async with tx._op_lock:
            await tx._drain_active_stream_unlocked()
            if not ops and do_commit and not tx._begun:
                tx._mark_committed_empty()
                return False
            prefix: Sequence[WireStmt] = () if tx._begun else tx._build_begin_prefix()
            try:
                op_res = await tx._guarded(
                    active_runner().run_pipeline_in_tx(
                        tx._conn,
                        self._engine,
                        ops,
                        prefix=prefix,
                        commit=do_commit,
                        local_settings=tx._local_settings,
                    ),
                    commit=do_commit,
                )
            except BaseException:
                self._clear_pending_tx_temps()
                raise
            self._commit_pending_tx_temps(tx)
            _resolve_handles(ops, op_res)
        return True

    async def _flush_in_tx(self, ops: list[_QueuedOp], *, do_commit: bool) -> None:
        tx = self._tx
        assert tx is not None
        if do_commit and tx._on_commit_cbs:
            outcome = ["unknown"]

            async def _run_commit() -> None:
                ran = await self._exec_in_tx_ops(tx, ops, do_commit=True)
                outcome[0] = "committed"
                if ran:
                    await tx._finish_fused_commit()
                else:
                    await tx._run_on_commit_callbacks()

            loop = asyncio.get_running_loop()
            task = loop.create_task(_run_commit(), eager_start=True)
            await await_shielded_commit_task(task, outcome)
            return
        if not await self._exec_in_tx_ops(tx, ops, do_commit=do_commit):
            return
        if do_commit:
            await tx._finish_fused_commit()

    def _standalone_envelope(self, *, has_timeout: bool) -> TxEnvelope:
        return TxEnvelope.for_standalone(
            self._engine,
            read_only=self._read_only,
            local_settings=self._local_settings,
            force_tx=has_timeout or self._has_stage,
        )

    async def _flush_standalone(self, ops: list[_QueuedOp]) -> None:
        has_timeout = any(op.compiled.timeout_ms is not None for op in ops)
        env = self._standalone_envelope(has_timeout=has_timeout)
        op_res = await active_runner().run_pipeline_standalone(
            self._engine,
            ops,
            env=env,
            local_settings=self._local_settings,
            standalone_temps=self._standalone_temps,
        )
        _resolve_handles(ops, op_res)
