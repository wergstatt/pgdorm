"""Read-only transactional handle (`ReadTransaction`)."""

import asyncio
from collections.abc import AsyncIterator
from typing import overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Table
from pgdorm.query import BoundQuery, CompiledQuery, ReadQuery, Select, select_expr
from pgdorm.query._internal import (
    CompiledDdl,
    compile_statement,
    hydration_target,
)
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    ddl_to_wire,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import (
    MissingErrorArg,
    OnCommitCb,
    close_active_stream,
    run_on_commit_callbacks,
    wrap_tx_timeout_batch,
)
from pgdorm.runtime._exec._probe_wire import (
    is_sql_cov_active,
    run_probed_in_tx,
)
from pgdorm.runtime._exec._read_executor import (
    _extract_server_json,
    check_one,
    check_one_or_none,
    hydrate_result,
    run_explain_on_conn,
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
    TxOptions,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
    pg_error_from_fields,
    prepare_exists_query,
    prepare_get_query,
    rows_to_json_bytes,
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
        "_conn",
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
    ) -> None:
        self._engine = engine
        self._conn: PgConnection = conn  # ty: ignore[invalid-assignment]
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options or TxOptions()
        self._local_settings = list(local_settings) if local_settings is not None else []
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

    async def _exec_raw(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        try:
            return await self._conn.execute_batch(stmts, on_flush=self._engine.record_flush)
        except asyncio.CancelledError:
            self._aborted = True
            self._conn.poisoned = True
            raise
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> list[WireStmtResult]:
        batch: list[WireStmt] = []
        if not self._begun:
            batch.extend(self._build_begin_prefix())
            self._begun = True
        offset = len(batch)
        batch.extend(stmts)
        results = await self._exec_raw(batch)
        return results[offset:]

    def _compile(self, stmt: object) -> CompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)  # ty: ignore[invalid-argument-type]

    async def _execute_compiled(
        self,
        compiled: CompiledQuery,
        *,
        stmt: object = None,
        wire_compiled: CompiledQuery | None = None,
    ) -> WireStmtResult:
        self._require_open()
        await self._drain_active_stream()
        if is_sql_cov_active():
            pre_stmts: list[WireStmt] = []
            if not self._begun:
                pre_stmts = self._build_begin_prefix()
                self._begun = True
            return await run_probed_in_tx(
                self._conn,
                self._engine,
                stmt,
                compiled,
                local_settings=self._local_settings,
                wire_compiled=wire_compiled,
                pre_stmts=pre_stmts,
            )
        exec_q = wire_compiled if wire_compiled is not None else compiled
        timeout_ms: int | None = getattr(exec_q, "timeout_ms", None)
        batch, res_idx = wrap_tx_timeout_batch(compiled_to_wire(exec_q), timeout_ms)
        return (await self._ensure_begun_and_exec(batch))[res_idx]

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        self._require_open()
        await self._drain_active_stream()
        await self._ensure_begun_and_exec([ddl_to_wire(ddl)])

    def compile(self, stmt: object) -> CompiledQuery:
        return self._compile(stmt)

    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return hydrate_result(res, stmt)  # ty: ignore[invalid-explicit-return]

    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )  # ty: ignore[invalid-explicit-return]

    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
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
    async def scalar(self, stmt: object) -> object: ...

    async def scalar(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))  # ty: ignore[invalid-argument-type]

    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...

    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...

    @overload
    async def scalar_or_none(self, stmt: object) -> object: ...

    async def scalar_or_none(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)  # ty: ignore[invalid-argument-type]
        return None if row is None else extract_scalar_row(row)

    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...

    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...

    @overload
    async def scalars(self, stmt: object) -> list[object]: ...

    async def scalars(self, stmt: object) -> list[object]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))  # ty: ignore[invalid-argument-type]

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        tbl, _, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await self._execute_compiled(compiled, stmt=tbl)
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
        res = await self._execute_compiled(compiled, stmt=stmt)
        rows = hydrate_rows(res.raw_rows, res.columns)
        return bool(extract_scalar_row(rows[0]))

    async def _run_tx_json(
        self, stmt: ReadQuery[object], *, mode: JsonMode, single: bool, allow_none: bool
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
        res = await self._execute_compiled(compiled, stmt=stmt)
        if single and allow_none:
            if (
                check_one_or_none(
                    res.raw_rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash
                )
                is None
            ):
                return None
        elif single:
            check_one(res.raw_rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)
        return rows_to_json_bytes(
            res.raw_rows, res.columns, target=hydration_target(stmt), single=single
        )

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        out = await self._run_tx_json(stmt, mode=mode, single=False, allow_none=False)
        assert out is not None
        return out

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        out = await self._run_tx_json(stmt, mode=mode, single=True, allow_none=False)
        assert out is not None
        return out

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._run_tx_json(stmt, mode=mode, single=True, allow_none=True)

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        self._require_open()
        if options is not None and not isinstance(options, ExplainOptions):
            raise TypeError(
                f"options must be an ExplainOptions instance, got {type(options).__name__}"
            )
        if options is not None and (options.role is not None or options.local_settings is not None):
            raise ValueError(
                "tx.explain() inherits the active transaction's role and local_settings"
            )
        await self._drain_active_stream()
        if not self._begun:
            await self._exec_raw(self._build_begin_prefix())
            self._begun = True
        compiled = self._compile(stmt)
        try:
            return await run_explain_on_conn(
                self._conn, self._engine, compiled, options=options, policy=policy, in_tx=True
            )
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]:
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        gen = self._stream_impl(stmt, batch_size)
        self._active_stream = gen
        return gen  # ty: ignore[invalid-explicit-return]

    async def _stream_impl(self, stmt: object, batch_size: int) -> AsyncIterator[list[object]]:
        self._require_open()
        compiled = self._compile(stmt)
        begin_prefix: list[WireStmt] = []
        if not self._begun:
            begin_prefix = self._build_begin_prefix()
            self._begun = True

        def _clear_stream() -> None:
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
        finally:
            await gen.aclose()  # ty: ignore[missing-attribute]

    def savepoint(self) -> Savepoint:
        self._require_open()
        return Savepoint(self, f"sp_{self._savepoint_count + 1}")  # ty: ignore[invalid-argument-type]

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
