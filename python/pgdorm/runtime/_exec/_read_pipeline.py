"""1-RTT read-only pipeline (`ReadPipeline`) with wavefront support and SQL coverage hooks."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self, overload

from pgdorm.enums import PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Table
from pgdorm.query import CompiledQuery, Executable, ReadQuery, Select, select_expr
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_search_path_prefix,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import (
    expand_pipeline_ops,
    extract_query_error_context,
    rollback_if_in_tx,
)
from pgdorm.runtime._exec._probe_pipeline import run_probed_pipeline_ops
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    PgConnection,
    PgKeyValue,
    PgWireError,
    PipeHandle,
    PoolEngine,
    PostgresError,
    WireStmt,
    WireStmtResult,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
    reraise_commit_error,
    reraise_wire_error,
    table_row_factory_for_target,
    translate_wire_error,
)

_MISSING = MISSING_ARG


class _ResolvableHandle(Protocol):
    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None: ...


class _PipelineTxProto(Protocol):
    _aborted: bool
    _begun: bool
    _local_settings: list[tuple[str, str]]
    _pending_temp_tables: set[str]
    _tx_temp_tables: set[str]

    @property
    def _conn(self) -> PgConnection: ...
    def _require_open(self) -> None: ...
    async def _drain_active_stream(self) -> None: ...
    def _build_begin_prefix(self) -> list[WireStmt]: ...
    def _mark_committed_empty(self) -> None: ...
    def _finish_fused_commit(self) -> Awaitable[None]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _QueuedOp:
    stmt: Executable[object] | None
    compiled: CompiledQuery
    handle: _ResolvableHandle | None
    wire: WireStmt


def _resolve_handles(ops: list[_QueuedOp], results: list[WireStmtResult]) -> None:
    for op, res in zip(ops, results, strict=True):
        if op.handle is None:
            continue
        target = hydration_target(op.stmt) if op.stmt is not None else None
        rows = hydrate_rows(res.rows, res.columns, target=target)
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
        ctx = extract_query_error_context(stmt, shape_hash=compiled.shape_hash)
        handle._bind_meta(
            table=ctx.table,
            tag=compiled.op_tag or ctx.tag,
            shape_hash=compiled.shape_hash,
            optimistic_lock_msg=optimistic_lock_msg,
        )
        rf = (
            table_row_factory_for_target(hydration_target(stmt))
            if (with_handle and stmt is not None)
            else None
        )
        wire = compiled_to_wire(compiled, row_factory_builder=rf)
        self._entries.append(
            _QueuedOp(
                stmt=stmt,
                compiled=compiled,
                handle=handle if with_handle else None,
                wire=wire,
            )
        )
        return handle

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

    async def _flush_in_tx_probed(
        self, tx: _PipelineTxProto, ops: list[_QueuedOp], *, do_commit: bool
    ) -> None:
        prefix: list[WireStmt] = []
        if not tx._begun:
            prefix = tx._build_begin_prefix()
            tx._begun = True
        try:
            op_res = await run_probed_pipeline_ops(
                tx._conn,
                self._engine,
                ops,
                prefix=prefix,
                commit=do_commit,
                in_tx=True,
                local_settings=tx._local_settings,
            )
        except asyncio.CancelledError:
            self._clear_pending_tx_temps()
            tx._aborted = True
            tx._conn.poisoned = True
            raise
        except BaseException as exc:  # noqa: BLE001 — cleanup & re-raise translated error
            self._clear_pending_tx_temps()
            if do_commit:
                tx._aborted = True
                reraise_commit_error(exc)
            reraise_wire_error(exc)
        self._commit_pending_tx_temps(tx)
        _resolve_handles(ops, op_res)
        if do_commit:
            await tx._finish_fused_commit()

    async def _flush_in_tx(self, ops: list[_QueuedOp], *, do_commit: bool) -> None:
        tx = self._tx
        assert tx is not None
        if not ops and do_commit and not tx._begun:
            tx._mark_committed_empty()
            return
        if is_sql_cov_active():
            await self._flush_in_tx_probed(tx, ops, do_commit=do_commit)
            return
        batch: list[WireStmt] = []
        if not tx._begun:
            batch.extend(tx._build_begin_prefix())
            tx._begun = True
        offset = len(batch)
        op_wires, op_indices, _ = expand_pipeline_ops(ops)
        batch.extend(op_wires)
        if do_commit:
            batch.append(WireStmt(sql="COMMIT"))
        conn: PgConnection = tx._conn
        try:
            results = await conn.execute_batch(
                batch, on_flush=self._engine.record_flush, stmt_offset=offset
            )
        except asyncio.CancelledError:
            self._clear_pending_tx_temps()
            tx._aborted = True
            conn.poisoned = True
            raise
        except BaseException as exc:  # noqa: BLE001 — cleanup & re-raise translated error
            self._clear_pending_tx_temps()
            if do_commit:
                tx._aborted = True
                reraise_commit_error(exc)
            reraise_wire_error(exc)
        self._commit_pending_tx_temps(tx)
        _resolve_handles(ops, [results[offset + idx] for idx in op_indices])
        if do_commit:
            await tx._finish_fused_commit()

    def _build_standalone_prefix(self, *, has_timeout: bool) -> tuple[list[WireStmt], bool]:
        need_tx = (
            self._read_only
            or has_timeout
            or self._has_stage
            or bool(self._local_settings)
            or bool(make_search_path_prefix(self._engine))
        )
        prefix: list[WireStmt] = []
        if need_tx:
            prefix.append(
                WireStmt(sql=build_begin_sql(read_only=True if self._read_only else None))
            )
            prefix.extend(make_search_path_prefix(self._engine))
            prefix.extend(make_set_configs_stmt(self._local_settings))
        return prefix, need_tx

    async def _flush_standalone_probed(self, ops: list[_QueuedOp]) -> None:
        _, _, has_timeout = expand_pipeline_ops(ops)
        prefix, need_tx = self._build_standalone_prefix(has_timeout=has_timeout)
        attempt = 0
        while True:
            conn = await self._engine.acquire()
            try:
                op_res = await run_probed_pipeline_ops(
                    conn,
                    self._engine,
                    ops,
                    prefix=prefix,
                    commit=need_tx,
                    in_tx=False,
                    local_settings=self._local_settings,
                )
            except BaseException as exc:  # noqa: BLE001 — rollback, retry stale plan, or re-raise
                await rollback_if_in_tx(conn)
                err = translate_wire_error(exc)
                if (
                    attempt == 0
                    and isinstance(err, PostgresError)
                    and err.sqlstate in ("0A000", "26000")
                ):
                    conn.clear_prepared_cache()
                    attempt += 1
                    continue
                reraise_wire_error(exc)
            else:
                if self._standalone_temps:
                    conn.initialized_temps.update(self._standalone_temps)
                _resolve_handles(ops, op_res)
                return
            finally:
                self._engine.release(conn)

    async def _flush_standalone(self, ops: list[_QueuedOp]) -> None:
        if is_sql_cov_active():
            await self._flush_standalone_probed(ops)
            return
        op_wires, op_indices, has_timeout = expand_pipeline_ops(ops)
        prefix, need_tx = self._build_standalone_prefix(has_timeout=has_timeout)
        offset = len(prefix)
        batch = [*prefix, *op_wires, *([WireStmt(sql="COMMIT")] if need_tx else [])]
        attempt = 0
        while True:
            conn = await self._engine.acquire()
            try:
                results = await conn.execute_batch(
                    batch, on_flush=self._engine.record_flush, stmt_offset=offset
                )
            except PgWireError as exc:
                await rollback_if_in_tx(conn)
                if attempt == 0 and exc.fields.sqlstate in ("0A000", "26000"):
                    attempt += 1
                    continue
                reraise_wire_error(exc)
            except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
                reraise_wire_error(exc)
            else:
                if self._standalone_temps:
                    conn.initialized_temps.update(self._standalone_temps)
                _resolve_handles(ops, [results[offset + idx] for idx in op_indices])
                return
            finally:
                self._engine.release(conn)
