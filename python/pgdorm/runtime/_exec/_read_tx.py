"""Read-only transactional handle (`ReadTransaction`)."""

import asyncio
import inspect
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from typing import overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import Setting
from pgdorm.query import CompiledQuery, Executable, ReadQuery
from pgdorm.query._internal import CompiledDdl, hydration_target
from pgdorm.runtime._exec._compile_wire import (
    TxEnvelope,
    ddl_to_wire,
    make_set_config_stmt,
)
from pgdorm.runtime._exec._exec_api import _MISSING, _ReadExecutor
from pgdorm.runtime._exec._exec_helpers import (
    OnCommitCb,
    close_active_stream,
    require_cardinality,
    resolve_query_error_context,
    run_on_commit_callbacks,
    validate_tx_explain_options,
)
from pgdorm.runtime._exec._read_executor import (
    _extract_server_json,
    run_tx_explain_on_conn,
)
from pgdorm.runtime._exec._read_pipeline import ReadPipeline
from pgdorm.runtime._exec._runner import active_runner
from pgdorm.runtime._exec._savepoint import Savepoint
from pgdorm.runtime._exec._stream import RowStream, stream_from_tx
from pgdorm.runtime._primitives import (
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgConnection,
    PgErrorFields,
    PoolEngine,
    TransactionTimeoutError,
    TxOptions,
    WireStmt,
    WireStmtResult,
    current_retry_tx_ctx,
    next_global_tx_id,
    pg_error_from_fields,
    reraise_commit_error,
    reraise_wire_error,
    reset_active_tx_meta,
    rows_to_json_bytes,
    set_active_tx_meta,
)

_ = _MISSING  # re-exported for sibling tx/pipeline modules


class ReadTransaction(_ReadExecutor):
    """Read-only transactional handle with lazy 1-RTT BEGIN fusing."""

    __slots__ = (
        "_aborted",
        "_active_stream",
        "_attempt",
        "_committed",
        "_conn_opt",
        "_deadline",
        "_engine",
        "_envelope",
        "_local_settings",
        "_on_commit_cbs",
        "_op_lock",
        "_options",
        "_pending_temp_tables",
        "_pool_mode",
        "_rolled_back",
        "_savepoint_count",
        "_savepoint_depth",
        "_search_path",
        "_stmt_guard",
        "_tx_id",
        "_tx_temp_tables",
    )

    def __init__(
        self,
        engine: PoolEngine,
        conn: PgConnection | None = None,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.SESSION,
        options: TxOptions | None = None,
        local_settings: list[tuple[str, str]] | None = None,
        deadline: float | None = None,
    ) -> None:
        self._engine = engine
        retry_ctx = current_retry_tx_ctx()
        if retry_ctx is not None:
            self._tx_id: int = retry_ctx[0]
            self._attempt: int | None = retry_ctx[1]
        else:
            self._tx_id = next_global_tx_id()
            self._attempt = None
        self._conn_opt: PgConnection | None = conn
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options or TxOptions()
        self._local_settings = list(local_settings) if local_settings is not None else []
        self._envelope = TxEnvelope.for_tx_options(
            engine, self._options, local_settings=self._local_settings, pool_mode=pool_mode
        )
        self._deadline = deadline
        self._committed = False
        self._rolled_back = False
        self._aborted = False
        self._savepoint_count = 0
        self._savepoint_depth = 0
        self._on_commit_cbs: list[OnCommitCb] = []
        self._pending_temp_tables: set[str] = set()
        self._tx_temp_tables: set[str] = set()
        self._active_stream: AsyncIterator[object] | None = None
        self._op_lock = asyncio.Lock()
        self._stmt_guard: Callable[[CompiledQuery], None] | None = None

    @property
    def _conn(self) -> PgConnection:
        assert self._conn_opt is not None
        return self._conn_opt

    @property
    def _begun(self) -> bool:
        return self._conn.tx_status != b"I"

    @property
    def search_path(self) -> str | None:
        return self._search_path

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    def _require_open(self) -> None:
        if self._committed:
            raise RuntimeError("Transaction is already committed")
        if self._rolled_back:
            raise RuntimeError("Transaction is already rolled back")
        if self._aborted:
            msg = "current transaction is aborted, commands ignored until end of transaction block"
            raise pg_error_from_fields(PgErrorFields(sqlstate="25P02", message=msg))

    def _ensure_open(self) -> None:
        self._require_open()

    def _build_begin_prefix(self) -> list[WireStmt]:
        return list(self._envelope.prefix)

    async def _drain_active_stream_unlocked(self) -> None:
        st, self._active_stream = self._active_stream, None
        await close_active_stream(st)

    async def _drain_active_stream(self) -> None:
        if self._active_stream is None:
            return
        async with self._op_lock:
            await self._drain_active_stream_unlocked()

    def _remaining_timeout(self) -> float | None:
        if self._deadline is None:
            return None
        remaining = self._deadline - asyncio.get_running_loop().time()
        if remaining <= 0.0:
            self._aborted = True
            raise TransactionTimeoutError(
                f"Transaction exceeded wall-clock timeout ({self._options.timeout})"
            )
        return remaining

    def _abort_and_poison(self) -> None:
        self._aborted = True
        self._conn.poisoned = True

    async def _guarded[T](
        self,
        work: Awaitable[T],
        *,
        enforce_deadline: bool = True,
        commit: bool = False,
    ) -> T:
        """Await wire work: apply the transaction deadline, mark aborted work, translate errors."""
        try:
            rem = self._remaining_timeout() if enforce_deadline else None
        except BaseException:
            if inspect.iscoroutine(work):
                work.close()
            raise
        tok = set_active_tx_meta(self._tx_id, self._attempt)
        try:
            return await (asyncio.wait_for(work, timeout=rem) if rem is not None else work)
        except TimeoutError as exc:
            self._abort_and_poison()
            timeout_err = TransactionTimeoutError(
                f"Transaction exceeded wall-clock timeout ({self._options.timeout})"
            )
            if commit:
                reraise_commit_error(timeout_err)
            raise timeout_err from exc
        except asyncio.CancelledError:
            self._abort_and_poison()
            raise
        except BaseException as exc:  # noqa: BLE001 — translate and re-raise wire or commit error
            if commit:
                self._aborted = True
                reraise_commit_error(exc)
            reraise_wire_error(exc)
        finally:
            reset_active_tx_meta(tok)

    async def _exec_raw_unlocked(
        self, stmts: list[WireStmt], *, enforce_deadline: bool = True
    ) -> list[WireStmtResult]:
        coro = (
            self._conn.execute_batch(
                stmts, on_flush=self._engine.record_flush, per_statement_timing=True
            )
            if self._engine.wants_per_stmt_timing()
            else self._conn.execute_batch(stmts, on_flush=self._engine.record_flush)
        )
        return await self._guarded(coro, enforce_deadline=enforce_deadline)

    async def _exec_raw(
        self, stmts: list[WireStmt], *, enforce_deadline: bool = True
    ) -> list[WireStmtResult]:
        async with self._op_lock:
            return await self._exec_raw_unlocked(stmts, enforce_deadline=enforce_deadline)

    @overload
    async def set_local[T](self, key: Setting[T], value: T) -> None: ...

    @overload
    async def set_local(self, key: str, value: str) -> None: ...

    async def set_local(self, key: Setting[object] | str, value: object) -> None:
        """Set a transaction-local PostgreSQL GUC (`set_config(name, val, true)`)."""
        self._require_open()
        if isinstance(key, Setting):
            guc_name, guc_val = key.name, key.encode(value)
        elif isinstance(key, str):
            if not isinstance(value, str):
                raise TypeError(
                    f"String set_local({key!r}, ...) expects str, got {type(value).__name__}"
                )
            guc_name, guc_val = key, value
        else:
            raise TypeError(f"set_local() key must be str or Setting, got {type(key).__name__}")
        if guc_name.lower() == "role":
            raise ValueError(
                "Cannot change 'role' via set_local(); pass role=pg.Role(...) to transaction()."
            )
        await self._ensure_begun_and_exec([make_set_config_stmt(guc_name, guc_val)])

    async def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        async with self._op_lock:
            await self._drain_active_stream_unlocked()
            batch: list[WireStmt] = []
            if not self._begun:
                batch.extend(self._build_begin_prefix())
            offset = len(batch)
            batch.extend(stmts)
            results = await self._exec_raw_unlocked(batch)
            return results[offset:]

    async def _execute_compiled(
        self,
        compiled: CompiledQuery,
        *,
        stmt: Executable[object] | None = None,
        wire_compiled: CompiledQuery | None = None,
        client_json: bool = False,
    ) -> WireStmtResult:
        if self._stmt_guard is not None:
            self._stmt_guard(compiled)
        async with self._op_lock:
            self._require_open()
            await self._drain_active_stream_unlocked()
            pre_stmts: Sequence[WireStmt] = () if self._begun else self._envelope.prefix
            return await self._guarded(
                active_runner().run_in_tx(
                    self._conn,
                    self._engine,
                    stmt,
                    compiled,
                    pre_stmts=pre_stmts,
                    wire_compiled=wire_compiled,
                    local_settings=self._local_settings,
                    client_json=client_json,
                )
            )

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        self._require_open()
        await self._ensure_begun_and_exec([ddl_to_wire(ddl)])

    def _exec_query(
        self, stmt: Executable[object], compiled: CompiledQuery
    ) -> Awaitable[WireStmtResult]:
        return self._execute_compiled(compiled, stmt=stmt)

    async def _exec_json_query(
        self,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        mode: JsonMode,
        single: bool,
        allow_none: bool,
    ) -> bytes | None:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        if mode is JsonMode.SERVER:
            res = await self._execute_compiled(
                compiled, stmt=stmt, wire_compiled=compiled.wrap_server_json(single=single)
            )
            return _extract_server_json(
                res, single=single, allow_none=allow_none, compiled=compiled, stmt=stmt
            )
        target = hydration_target(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt, client_json=(target is None))
        if single and not require_cardinality(
            len(res.rows),
            allow_none=allow_none,
            ctx=resolve_query_error_context(stmt, compiled=compiled),
        ):
            return None
        return rows_to_json_bytes(
            res.rows,
            res.columns,
            target=target,
            single=single,
            shape_hash=compiled.shape_hash,
        )

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        validate_tx_explain_options(options)
        compiled = self._compile(stmt)
        if self._stmt_guard is not None:
            self._stmt_guard(compiled)
        async with self._op_lock:
            self._require_open()
            await self._drain_active_stream_unlocked()
            begin_prefix = [] if self._begun else self._build_begin_prefix()
            return await self._guarded(
                run_tx_explain_on_conn(
                    self._conn,
                    self._engine,
                    compiled,
                    options=options,
                    policy=policy,
                    begin_prefix=begin_prefix,
                )
            )

    def _exec_stream[T](
        self, stmt: Executable[T], *, batch_size: int = 1000
    ) -> AsyncIterator[list[T]]:
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        prev = self._active_stream
        holder: list[AsyncIterator[object]] = []
        stream = RowStream(
            self._stream_impl(stmt, batch_size, prev_stream=prev, self_holder=holder),
            lock=self._op_lock,
        )
        holder.append(stream)
        self._active_stream = stream
        return stream

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]:
        return self._exec_stream(stmt, batch_size=batch_size)

    async def _stream_impl[T](
        self,
        stmt: Executable[T],
        batch_size: int,
        *,
        prev_stream: AsyncIterator[object] | None = None,
        self_holder: Sequence[AsyncIterator[object]] = (),
    ) -> AsyncGenerator[list[T]]:
        self._require_open()
        await close_active_stream(prev_stream)
        compiled = self._compile(stmt)
        if self._stmt_guard is not None:
            self._stmt_guard(compiled)
        begin_prefix = [] if self._begun else self._build_begin_prefix()

        def _clear_stream() -> None:
            if not self_holder or self._active_stream is self_holder[0]:
                self._active_stream = None

        gen = stream_from_tx(
            self._conn,
            self._engine,
            stmt,
            compiled,
            batch_size=batch_size,
            begin_prefix=begin_prefix,
            local_settings=self._local_settings,
            on_done=_clear_stream,
        )
        try:
            while True:
                try:
                    batch = await self._guarded(gen.__anext__())
                except StopAsyncIteration:
                    break
                yield batch
        finally:
            await gen.aclose()

    def savepoint(self) -> Savepoint:
        self._require_open()
        return Savepoint(self, f"sp_{self._savepoint_count + 1}")

    def pipeline(self, *, commit: bool = False) -> ReadPipeline:
        self._require_open()
        if commit and self._savepoint_depth > 0:
            raise RuntimeError("Cannot use pipeline(commit=True) inside an active savepoint")
        return ReadPipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            tx=self,
            commit=commit,
            read_only=True,
        )

    def _mark_committed_empty(self) -> None:
        self._committed = True

    async def _finish_fused_commit(self) -> None:
        self._committed = True
        self._conn.initialized_temps.update(self._pending_temp_tables)
        self._pending_temp_tables.clear()
        await self._run_on_commit_callbacks()

    async def _run_on_commit_callbacks(self) -> None:
        await run_on_commit_callbacks(self._on_commit_cbs)
