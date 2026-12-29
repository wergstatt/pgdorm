"""Read-only transactional handle (`ReadTransaction`)."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Setting, Table
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, ReadQuery, Select, select_expr
from pgdorm.query._internal import CompiledDdl, compile_statement, hydration_target
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    ddl_to_wire,
    make_set_config_stmt,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import (
    MissingErrorArg,
    OnCommitCb,
    close_active_stream,
    run_on_commit_callbacks,
    validate_tx_explain_options,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active, run_probed_in_tx
from pgdorm.runtime._exec._read_executor import (
    _extract_server_json,
    check_one,
    check_one_or_none,
    hydrate_result,
    run_tx_explain_on_conn,
    unpack_scalar_list,
)
from pgdorm.runtime._exec._read_pipeline import ReadPipeline
from pgdorm.runtime._exec._savepoint import Savepoint
from pgdorm.runtime._exec._stream import stream_from_tx
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgConnection,
    PgErrorFields,
    PgKeyValue,
    PgWireError,
    PoolEngine,
    TransactionTimeoutError,
    TxOptions,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
    pg_error_from_fields,
    prepare_exists_query,
    prepare_get_query,
    rows_to_json_bytes,
    table_row_factory_for_target,
    translate_wire_error,
)

_MISSING = MISSING_ARG


class ReadTransaction:
    """Read-only transactional handle with lazy 1-RTT BEGIN fusing."""

    __slots__ = (
        "_aborted",
        "_active_stream",
        "_begun",
        "_committed",
        "_conn_opt",
        "_deadline",
        "_engine",
        "_local_settings",
        "_on_commit_cbs",
        "_options",
        "_pending_temp_tables",
        "_pool_mode",
        "_rolled_back",
        "_savepoint_count",
        "_savepoint_depth",
        "_search_path",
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
        self._conn_opt: PgConnection | None = conn
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options or TxOptions()
        self._local_settings = list(local_settings) if local_settings is not None else []
        self._deadline = deadline
        self._begun = False
        self._committed = False
        self._rolled_back = False
        self._aborted = False
        self._savepoint_count = 0
        self._savepoint_depth = 0
        self._on_commit_cbs: list[OnCommitCb] = []
        self._pending_temp_tables: set[str] = set()
        self._tx_temp_tables: set[str] = set()
        self._active_stream: AsyncIterator[object] | None = None

    @property
    def _conn(self) -> PgConnection:
        assert self._conn_opt is not None
        return self._conn_opt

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
        sql = build_begin_sql(
            isolation=self._options.isolation,
            read_only=self._options.read_only,
            deferrable=self._options.deferrable,
        )
        stmts: list[WireStmt] = [WireStmt(sql=sql)]
        pairs: list[tuple[str, str]] = []
        if self._pool_mode is PoolMode.TRANSACTION and self._engine.search_path_sql is not None:
            pairs.append(("search_path", self._engine.search_path_sql))
        pairs.extend(self._local_settings)
        stmts.extend(make_set_configs_stmt(pairs))
        return stmts

    async def _drain_active_stream(self) -> None:
        st, self._active_stream = self._active_stream, None
        await close_active_stream(st)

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

    async def _exec_raw(
        self, stmts: list[WireStmt], *, enforce_deadline: bool = True
    ) -> list[WireStmtResult]:
        rem = self._remaining_timeout() if enforce_deadline else None
        try:
            coro = self._conn.execute_batch(stmts, on_flush=self._engine.record_flush)
            if rem is not None:
                return await asyncio.wait_for(coro, timeout=rem)
            return await coro
        except TimeoutError as exc:
            self._aborted = True
            self._conn.poisoned = True
            raise TransactionTimeoutError(
                f"Transaction exceeded wall-clock timeout ({self._options.timeout})"
            ) from exc
        except asyncio.CancelledError:
            self._aborted = True
            self._conn.poisoned = True
            raise
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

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
        await self._drain_active_stream()
        await self._ensure_begun_and_exec([make_set_config_stmt(guc_name, guc_val)])

    async def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        batch: list[WireStmt] = []
        if not self._begun:
            batch.extend(self._build_begin_prefix())
            self._begun = True
        offset = len(batch)
        batch.extend(stmts)
        results = await self._exec_raw(batch)
        return results[offset:]

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    async def _execute_compiled(
        self,
        compiled: CompiledQuery,
        *,
        stmt: Executable[object] | None = None,
        wire_compiled: CompiledQuery | None = None,
        client_json: bool = False,
    ) -> WireStmtResult:
        self._require_open()
        await self._drain_active_stream()
        if is_sql_cov_active():
            rem = self._remaining_timeout()
            pre_stmts: list[WireStmt] = []
            if not self._begun:
                pre_stmts = self._build_begin_prefix()
                self._begun = True
            try:
                coro = run_probed_in_tx(
                    self._conn,
                    self._engine,
                    stmt,
                    compiled,
                    local_settings=self._local_settings,
                    wire_compiled=wire_compiled,
                    pre_stmts=pre_stmts,
                    client_json=client_json,
                )
                return await (asyncio.wait_for(coro, timeout=rem) if rem is not None else coro)
            except TimeoutError as exc:
                self._aborted = True
                self._conn.poisoned = True
                raise TransactionTimeoutError(
                    f"Transaction exceeded wall-clock timeout ({self._options.timeout})"
                ) from exc
            except asyncio.CancelledError:
                self._aborted = True
                self._conn.poisoned = True
                raise
        exec_q = wire_compiled if wire_compiled is not None else compiled
        raw_json = wire_compiled is not None
        rf = (
            None
            if (raw_json or client_json or stmt is None)
            else table_row_factory_for_target(hydration_target(stmt))
        )
        wire = compiled_to_wire(
            exec_q,
            raw_json=raw_json,
            client_json=client_json,
            row_factory_builder=rf,
        )
        batch, res_idx = wrap_tx_timeout_batch(wire, exec_q.timeout_ms)
        return (await self._ensure_begun_and_exec(batch))[res_idx]

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        self._require_open()
        await self._drain_active_stream()
        await self._ensure_begun_and_exec([ddl_to_wire(ddl)])

    def compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return self._compile(stmt)

    async def _exec_all[T](self, stmt: Executable[T]) -> list[T]:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return hydrate_result(res, stmt)

    async def _exec_one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )

    async def _exec_one_or_none[T](self, stmt: Executable[T]) -> T | None:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )

    async def all[T](self, stmt: ReadQuery[T]) -> list[T]:
        return await self._exec_all(stmt)

    async def one[T](self, stmt: ReadQuery[T], *, error: MissingErrorArg = None) -> T:
        return await self._exec_one(stmt, error=error)

    async def one_or_none[T](self, stmt: ReadQuery[T]) -> T | None:
        return await self._exec_one_or_none(stmt)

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

    async def _get_impl(self, target: object, pk_value: object) -> object:
        tbl, stmt, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await self._execute_compiled(compiled, stmt=stmt)
        rows = hydrate_rows(res.rows, res.columns, target=tbl)
        return check_one_or_none(rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        return await self._get_impl(target, pk_value)

    async def _exists_impl(self, target: object, value: object = _MISSING) -> bool:
        stmt, compiled = prepare_exists_query(
            target,
            None if value is _MISSING else value,
            has_value=(value is not _MISSING),
            search_path=self._search_path,
        )
        res = await self._execute_compiled(compiled, stmt=stmt)
        rows = hydrate_rows(res.rows, res.columns)
        return bool(extract_scalar_row(rows[0]))

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, value: object = _MISSING) -> bool:
        return await self._exists_impl(target, value)

    async def _run_tx_json(
        self, stmt: Executable[object], *, mode: JsonMode, single: bool, allow_none: bool
    ) -> bytes | None:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        compiled = self._compile(stmt)
        if mode is JsonMode.SERVER:
            res = await self._execute_compiled(
                compiled, stmt=stmt, wire_compiled=compiled.wrap_server_json(single=single)
            )
            return _extract_server_json(
                res, single=single, allow_none=allow_none, compiled=compiled
            )
        target = hydration_target(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt, client_json=(target is None))
        if single and allow_none:
            if (
                check_one_or_none(res.rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)
                is None
            ):
                return None
        elif single:
            check_one(res.rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)
        return rows_to_json_bytes(
            res.rows,
            res.columns,
            target=target,
            single=single,
            shape_hash=compiled.shape_hash,
        )

    async def _exec_json(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        out = await self._run_tx_json(stmt, mode=mode, single=False, allow_none=False)
        assert out is not None
        return out

    async def _exec_json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        out = await self._run_tx_json(stmt, mode=mode, single=True, allow_none=False)
        assert out is not None
        return out

    async def _exec_json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._run_tx_json(stmt, mode=mode, single=True, allow_none=True)

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json(stmt, mode=mode)

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        self._require_open()
        validate_tx_explain_options(options)
        await self._drain_active_stream()
        begin_prefix = [] if self._begun else self._build_begin_prefix()
        compiled = self._compile(stmt)
        try:
            return await run_tx_explain_on_conn(
                self._conn,
                self._engine,
                compiled,
                options=options,
                policy=policy,
                begin_prefix=begin_prefix,
            )
        except asyncio.CancelledError:
            self._aborted = True
            self._conn.poisoned = True
            raise
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc
        finally:
            self._begun = True

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    def _exec_stream[T](
        self, stmt: Executable[T], *, batch_size: int = 1000
    ) -> AsyncIterator[list[T]]:
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        prev = self._active_stream
        holder: list[AsyncIterator[object]] = []
        gen = self._stream_impl(stmt, batch_size, prev_stream=prev, self_holder=holder)
        holder.append(gen)
        self._active_stream = gen
        return gen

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
        begin_prefix: list[WireStmt] = []
        if not self._begun:
            begin_prefix = self._build_begin_prefix()
            self._begun = True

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
            async for batch in gen:
                yield batch
        except asyncio.CancelledError:
            self._aborted = True
            self._conn.poisoned = True
            raise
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
