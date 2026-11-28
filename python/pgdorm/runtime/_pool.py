import asyncio
import random
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Literal, Self, overload

from pgdorm._pgdorm import (
    ArrowStream,
    RetryablePgError,
    RustCompiledDdl,
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustSession,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.query import (
    BoundQuery,
    CompiledQuery,
    CopyOnError,
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    LateralJsonb,
    Merge,
    NestedRecords,
    PoolMode,
    Select,
    SetOp,
    Statement,
    Update,
    WithQuery,
    compile_copy_from,
    compile_copy_to,
    compile_create_partition,
    compile_stage_batch,
    compile_statement,
    compile_type_table_seed,
    func,
    hydration_target,
    select_expr,
    update,
)
from pgdorm.query import compile as compile_query
from pgdorm.runtime._listen import Listener
from pgdorm.runtime._pipeline import Pipeline
from pgdorm.runtime._split import (
    SplitRelation,
    SplitResult,
    build_child_queries,
    group_split_children,
)
from pgdorm.runtime._telemetry import PoolStats, TelemetryHook
from pgdorm.runtime._trace import ExplainPlan, Trace, wire_flush_from_raw
from pgdorm.schema import (
    Col,
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    Patch,
    SchemaLintError,
    Table,
    xmin,
)

IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]


class RowStream[RetT](AsyncIterator[list[RetT]]):
    """Incremental async batch stream avoiding PEP 525 lazy generator retention on `break`."""

    __slots__ = ("_close_cb", "_open_fn", "_rust")

    def __init__(
        self,
        open_fn: Callable[[], Awaitable[RustRowStream]],
        *,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._open_fn = open_fn
        self._close_cb = on_close
        self._rust: RustRowStream | None = None

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> list[RetT]:
        if self._rust is None:
            self._rust = await self._open_fn()
        batch = await self._rust.next_batch()
        if batch is None:
            await self.aclose()
            raise StopAsyncIteration
        return batch

    async def aclose(self) -> None:
        rust = self._rust
        self._rust = None
        if rust is not None:
            await rust.close()
        cb = self._close_cb
        self._close_cb = None
        if cb is not None:
            await cb()


class _ReadExecutor:
    """Read-only typed query surface shared by pools and transactions."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None

    def _compile(
        self,
        stmt: Statement[Any]
        | BoundQuery[Any]
        | SetOp
        | WithQuery
        | LateralJsonb
        | NestedRecords[Any, Any],
    ) -> RustCompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    def compile(
        self,
        stmt: Statement[Any]
        | BoundQuery[Any]
        | SetOp
        | WithQuery
        | LateralJsonb
        | NestedRecords[Any, Any],
    ) -> CompiledQuery:
        return compile_query(stmt, search_path=self._search_path)

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: Any
    ) -> list[Any]:
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydrate_cls)
        return rows

    async def _run_read_json(self, compiled: RustCompiledQuery, *, single_object: bool) -> bytes:
        return await self._rust.execute_json(compiled, single_object=single_object)

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        return await self._rust.execute_arrow(compiled)

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, str]], *, batch_size: int
    ) -> ArrowStream:
        return await self._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    @overload
    async def all[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> list[RetT]: ...

    @overload
    async def all[ParentT: Table, ChildT: Table](
        self, stmt: NestedRecords[ParentT, ChildT]
    ) -> list[tuple[ParentT, list[ChildT]]]: ...

    @overload
    async def all(self, stmt: SetOp | WithQuery | LateralJsonb) -> list[tuple[Any, ...]]: ...

    async def all(self, stmt: Any) -> list[Any]:
        compiled = self._compile(stmt)
        return await self._run_read_compiled(compiled, hydrate_cls=hydration_target(stmt))

    @overload
    async def one[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> RetT: ...

    @overload
    async def one(self, stmt: SetOp | WithQuery | LateralJsonb) -> tuple[Any, ...]: ...

    async def one(self, stmt: Any) -> Any:
        rows = await self.all(stmt)
        if not rows:
            raise NoResultError("Expected exactly 1 row, got 0")
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected exactly 1 row, got {len(rows)}")
        return rows[0]

    async def one_or_none[T: Table](self, stmt: Select[T] | BoundQuery[T]) -> T | None:
        return await self._one_or_none_impl(stmt)

    async def _one_or_none_impl(self, stmt: Any) -> Any:
        rows: list[Any] = await self.all(stmt)
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    def _stream_compiled(
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: Any,
    ) -> RowStream[Any]:
        return RowStream(
            lambda: self._rust.open_stream(compiled, batch_size=batch_size, hydrate_cls=hydrate_cls)
        )

    @overload
    def stream[RetT](
        self, stmt: Select[RetT] | BoundQuery[RetT], *, batch_size: int = 1000
    ) -> RowStream[RetT]: ...

    @overload
    def stream(
        self, stmt: SetOp | WithQuery | LateralJsonb, *, batch_size: int = 1000
    ) -> RowStream[tuple[Any, ...]]: ...

    def stream(self, stmt: Any, *, batch_size: int = 1000) -> RowStream[Any]:
        """Stream hydrated batches incrementally while preserving `Execute { max_rows: 0 }`."""
        compiled = self._compile(stmt)
        return self._stream_compiled(
            compiled, batch_size=batch_size, hydrate_cls=hydration_target(stmt)
        )

    async def json(
        self, stmt: Select[Any] | BoundQuery[Any] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        """Encode query results directly from PG binary wire to UTF-8 JSON bytes in Rust."""
        compiled = self._compile(stmt)
        return await self._run_read_json(compiled, single_object=False)

    async def json_one(
        self, stmt: Select[Any] | BoundQuery[Any] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        """Encode a single-row query result directly from PG binary wire to UTF-8 JSON bytes."""
        compiled = self._compile(stmt)
        return await self._run_read_json(compiled, single_object=True)

    async def arrow(self, stmt: Select[Any] | SetOp | WithQuery | LateralJsonb) -> ArrowStream:
        compiled = self._compile(stmt)
        return await self._run_read_arrow(compiled)

    async def copy_to_arrow(
        self,
        source: type[Table] | Select[Any],
        *,
        batch_size: int = 65_536,
    ) -> ArrowStream:
        copy_sql, col_specs = compile_copy_to(source, search_path=self._search_path)
        return await self._run_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)


class _WriteExecutor(_ReadExecutor):
    """Read-write typed query execution mixin for `Pool` and `Transaction`."""

    __slots__ = ()

    @overload
    async def all[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> list[RetT]: ...

    @overload
    async def all[ParentT: Table, ChildT: Table](
        self, stmt: NestedRecords[ParentT, ChildT]
    ) -> list[tuple[ParentT, list[ChildT]]]: ...

    @overload
    async def all(self, stmt: SetOp | WithQuery | LateralJsonb) -> list[tuple[Any, ...]]: ...

    @overload
    async def all[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | InsertSubtype[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> list[RetT]: ...

    async def all(self, stmt: Any) -> list[Any]:
        compiled = self._compile(stmt)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        return rows

    @overload
    async def one[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> RetT: ...

    @overload
    async def one(self, stmt: SetOp | WithQuery | LateralJsonb) -> tuple[Any, ...]: ...

    @overload
    async def one[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | InsertSubtype[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> RetT: ...

    async def one(self, stmt: Any) -> Any:
        return await super().one(stmt)

    async def one_or_none[T: Table](
        self, stmt: Select[T] | Insert[T, T] | BoundQuery[T]
    ) -> T | None:
        return await self._one_or_none_impl(stmt)

    async def json(
        self, stmt: Statement[Any] | BoundQuery[Any] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=False)

    async def json_one(
        self, stmt: Statement[Any] | BoundQuery[Any] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=True)

    async def arrow(self, stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb) -> ArrowStream:
        compiled = self._compile(stmt)
        return await self._rust.execute_arrow(compiled)

    async def notify(self, channel: str, payload: str = "") -> None:
        compiled = self._compile(select_expr(func("pg_notify", channel, payload)))
        await self._rust.execute_compiled(compiled)

    async def execute(self, stmt: Any) -> int:
        compiled = self._compile(stmt)
        _, rows_affected = await self._rust.execute_compiled(compiled)
        return rows_affected

    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T:
        """Apply a `Patch[T]` guarded by PostgreSQL `xmin` optimistic concurrency in 1 RTT (E9)."""
        cls = type(instance)
        if not cls.__pg_optimistic_lock__:
            raise SchemaLintError(
                f"{cls.__name__} does not enable optimistic_lock=True; "
                "declare `class MyTable(pg.Table, optimistic_lock=True):` to use xmin locking."
            )
        expected_xmin = instance.xmin
        if expected_xmin is None:
            raise OptimisticLockError(
                f"Cannot run update_versioned on {cls.__name__} without a hydrated xmin token"
            )
        pk_cols = [c for c in cls.__pg_columns__.values() if c.primary_key]
        pred = xmin(cls) == expected_xmin
        for pk_col in pk_cols:
            pred = pred & (pk_col == getattr(instance, pk_col.slot_name))
        rows = await self.all(update(cls).patch(patch).where(pred).returning(cls))
        if not rows:
            raise OptimisticLockError(
                f"Concurrent modification detected on {cls.__name__} (stale xmin={expected_xmin})"
            )
        return rows[0]

    async def copy_from_arrow(
        self,
        table: type[Table],
        source: Any,
        *,
        columns: Sequence[Col[Any]] | None = None,
        on_error: CopyOnError = "stop",
    ) -> int:
        copy_sql, col_types, text_format, requires_pg19 = compile_copy_from(
            table,
            columns=columns,
            on_error=on_error,
            search_path=self._search_path,
        )
        return await self._rust.copy_from_arrow(
            copy_sql,
            col_types,
            source,
            text_format=text_format,
            requires_pg19=requires_pg19,
        )

    async def _execute_ddl(self, ddl: RustCompiledDdl) -> None:
        await self._rust.execute_ddl(ddl)

    async def _execute_compiled(self, query: RustCompiledQuery) -> None:
        await self._rust.execute_compiled(query)


class ReadTransaction(_ReadExecutor):
    """Read-only transaction backed by `BEGIN READ ONLY` (mutations rejected by `ty` and PG)."""

    __slots__ = ("_pool_mode", "_rust", "_search_path")

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = "direct",
    ) -> None:
        self._rust: RustTx = rust_tx
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode


class Transaction(_WriteExecutor, ReadTransaction):
    """Read-write transaction supporting DML, staging, savepoints, and pipelining."""

    __slots__ = ()

    async def advisory_xact_lock(self, key: str) -> None:
        """Acquire a transaction-scoped PostgreSQL advisory lock (PgBouncer-safe)."""
        compiled = self._compile(select_expr(func("pg_advisory_xact_lock", func("hashtext", key))))
        await self._rust.execute_compiled(compiled)

    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[Col[Any]] = (),
        analyze: bool = True,
    ) -> None:
        queries = compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            index_on=index_on,
            analyze=analyze,
        )
        await self._rust.execute_pipeline(queries, commit=False)

    @asynccontextmanager
    async def pipeline(self, *, commit: bool = False) -> AsyncGenerator[Pipeline]:
        pipe = Pipeline(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            commit=commit,
        )
        yield pipe
        await pipe._finish()

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[str]:
        name = await self._rust.savepoint()
        try:
            yield name
        except BaseException:
            await self._rust.rollback_to_savepoint(name)
            raise
        else:
            await self._rust.release_savepoint(name)


class Connection:
    """Single physical connection handle passed to `after_connect` callbacks."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_session: RustSession, *, search_path: str | None = None) -> None:
        self._rust = rust_session
        self._search_path = search_path

    async def all[RetT](self, stmt: Statement[RetT]) -> list[RetT]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        return rows

    async def execute(self, stmt: Statement[Any]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        _, affected = await self._rust.execute_compiled(compiled)
        return affected


class ReadPool(_ReadExecutor):
    """Read-only pool enforcing `BEGIN READ ONLY` at runtime and rejecting writes in `ty`."""

    __slots__ = ("_owns_pool", "_pool_mode", "_rust", "_search_path")

    def __init__(
        self,
        rust_pool: RustPool,
        search_path: str | None = None,
        *,
        pool_mode: PoolMode = "direct",
        owns_pool: bool = True,
    ) -> None:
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
        search_path: str | None = None,
        pool_mode: PoolMode = "direct",
        prepared_statements: bool = True,
        acquire_timeout: float | None = 30.0,
        max_lifetime: float | None = None,
        idle_timeout: float | None = None,
        test_before_acquire: bool = False,
        application_name: str | None = None,
        after_connect: Callable[[Connection], Awaitable[None]] | None = None,
        telemetry: TelemetryHook | None = None,
    ) -> Self:
        wrapped_hook: Callable[[RustSession], Awaitable[None]] | None = None
        if after_connect is not None:
            user_cb = after_connect

            async def _run_after_connect(rust_sess: RustSession) -> None:
                await user_cb(Connection(rust_sess, search_path=search_path))

            wrapped_hook = _run_after_connect

        rust_pool = await RustPool.connect(
            dsn,
            max_size=max_size,
            search_path=search_path,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
            acquire_timeout=acquire_timeout,
            max_lifetime=max_lifetime,
            idle_timeout=idle_timeout,
            test_before_acquire=test_before_acquire,
            application_name=application_name,
            after_connect=wrapped_hook,
        )
        pool = cls(rust_pool, search_path=search_path, pool_mode=pool_mode, owns_pool=True)
        if telemetry is not None:
            pool.set_telemetry(telemetry)
        return pool

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: Any
    ) -> list[Any]:
        # Fuses `BEGIN READ ONLY` + query + `COMMIT` into 1 single wire RTT.
        rust_tx = await self._rust.begin(read_only=True)
        try:
            results = await rust_tx.execute_pipeline(
                [compiled],
                commit=True,
                hydrate_classes=[hydrate_cls],
            )
        except BaseException:
            await rust_tx.rollback()
            raise
        rows, _ = results[0]
        return rows

    async def _run_read_json(self, compiled: RustCompiledQuery, *, single_object: bool) -> bytes:
        async with self.read_transaction() as tx:
            return await tx._rust.execute_json(compiled, single_object=single_object)

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        async with self.read_transaction() as tx:
            return await tx._rust.execute_arrow(compiled)

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, str]], *, batch_size: int
    ) -> ArrowStream:
        async with self.read_transaction() as tx:
            return await tx._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    def _stream_compiled(
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: Any,
    ) -> RowStream[Any]:
        tx_box: list[RustTx] = []

        async def _open() -> RustRowStream:
            rust_tx = await self._rust.begin(read_only=True)
            tx_box.append(rust_tx)
            return await rust_tx.open_stream(
                compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
            )

        async def _close() -> None:
            if tx_box:
                await tx_box.pop().commit()

        return RowStream(_open, on_close=_close)

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        if hook is None:
            self._rust.set_telemetry_callback(None)
        else:
            self._rust.set_telemetry_callback(lambda raw: hook.on_flush(wire_flush_from_raw(raw)))

    def stats(self) -> PoolStats:
        return PoolStats.from_raw(self._rust.stats())

    @property
    def server_version_num(self) -> int:
        return self._rust.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._rust.is_pg19

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def prepared_statements(self) -> bool:
        return self._rust.prepared_statements

    async def close(self) -> None:
        if self._owns_pool:
            self._rust.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def explain(
        self,
        stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb,
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
    ) -> ExplainPlan:
        compiled = self._compile(stmt)
        raw_json = await self._rust.explain_compiled(
            compiled,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
        )
        return ExplainPlan(compiled.sql, raw_json)

    @asynccontextmanager
    async def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
    ) -> AsyncGenerator[ReadTransaction]:
        settings = list(local_settings.items()) if local_settings else None
        rust_tx = await self._rust.begin(
            isolation=isolation,
            read_only=True,
            deferrable=deferrable,
            local_settings=settings,
        )
        tx = ReadTransaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
        try:
            yield tx
        except BaseException:
            await rust_tx.rollback()
            raise
        else:
            await rust_tx.commit()

    async def split_load[ParentT: Table](
        self,
        parent_stmt: Select[ParentT],
        *,
        relations: Sequence[SplitRelation],
        dedup: bool = True,
    ) -> SplitResult[ParentT]:
        """Load parents + N child collections under REPEATABLE READ in 2 total RTTs."""
        rust_tx = await self._rust.begin(isolation="repeatable_read", read_only=True)
        try:
            tx = Transaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
            parents = await tx.all(parent_stmt)
            if not parents or not relations:
                await rust_tx.commit()
                return SplitResult(
                    parents=tuple(parents),
                    children={r.name: {} for r in relations},
                )
            child_specs = build_child_queries(parents, relations)
            handles: list[tuple[SplitRelation, Any]] = []
            async with tx.pipeline(commit=True) as pipe:
                for rel, q in child_specs:
                    handles.append((rel, pipe.add(q)))
            grouped = group_split_children(
                parents,
                [(rel, h.all()) for rel, h in handles],
                dedup=dedup,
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


class Pool(_WriteExecutor, ReadPool):
    """Read-write connection pool; call `pool.read_only()` to obtain a narrowed `ReadPool` view."""

    __slots__ = ()

    def _stream_compiled(
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: Any,
    ) -> RowStream[Any]:
        return _ReadExecutor._stream_compiled(
            self, compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
        )

    def read_only(self) -> ReadPool:
        """Return a zero-copy `ReadPool` view sharing this pool without closing it on exit."""
        return ReadPool(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            owns_pool=False,
        )

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> None:
        await self._rust.execute_ddl(
            RustCompiledDdl.create_schema(name, if_not_exists=if_not_exists)
        )

    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> None:
        await self._rust.execute_ddl(
            RustCompiledDdl.drop_schema(name, if_exists=if_exists, cascade=cascade)
        )

    async def _deallocate_all(self) -> None:
        await self._rust.execute_ddl(RustCompiledDdl.deallocate_all())

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._rust._debug_leave_conn_in_tx()

    async def create_all(self, *tables: type[Table]) -> list[str]:
        executed: list[str] = []
        async with self.transaction() as tx:
            for tbl in tables:
                ddls = RustCompiledDdl.create_table_from_ir(
                    tbl._to_ir_spec(),
                    default_schema=self._search_path,
                )
                for ddl in ddls:
                    await tx._execute_ddl(ddl)
                    executed.append(ddl.sql)
                if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
                    target_schema = tbl.__pg_schema__ or self._search_path
                    seed_sql, compiled = compile_type_table_seed(tbl, search_path=target_schema)
                    await tx._execute_compiled(compiled)
                    executed.append(seed_sql)
        return executed

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        ddl = compile_create_partition(
            parent,
            name=name,
            for_values=for_values,
            default=default,
            search_path=self._search_path,
        )
        await self._rust.execute_ddl(ddl)
        return ddl.sql

    @asynccontextmanager
    async def listen(self, channel: str, *extra_channels: str) -> AsyncGenerator[Listener]:
        rust_listener = await self._rust.listen([channel, *extra_channels])
        listener = Listener(rust_listener)
        try:
            yield listener
        finally:
            await listener.close()

    @asynccontextmanager
    async def pipeline(self) -> AsyncGenerator[Pipeline]:
        pipe = Pipeline(self._rust, search_path=self._search_path, pool_mode=self._pool_mode)
        yield pipe
        await pipe._finish()

    @asynccontextmanager
    async def _transaction_cm(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AsyncGenerator[Any]:
        settings = list(local_settings.items()) if local_settings else None
        rust_tx = await self._rust.begin(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=settings,
            max_savepoints=max_savepoints,
        )
        tx: ReadTransaction = (
            ReadTransaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
            if read_only
            else Transaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
        )
        try:
            yield tx
        except BaseException:
            await rust_tx.rollback()
            raise
        else:
            await rust_tx.commit()

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AbstractAsyncContextManager[Any]:
        return self._transaction_cm(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=local_settings,
            max_savepoints=max_savepoints,
        )

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[Any], Awaitable[R]],
        *,
        max_attempts: int = 3,
        base_delay: float = 0.05,
        max_delay: float = 1.0,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if base_delay < 0 or max_delay < 0:
            raise ValueError("base_delay and max_delay must be >= 0")
        for attempt in range(1, max_attempts + 1):
            try:
                async with self._transaction_cm(
                    isolation=isolation,
                    read_only=read_only,
                    deferrable=deferrable,
                    local_settings=local_settings,
                    max_savepoints=max_savepoints,
                ) as tx:
                    return await fn(tx)
            except RetryablePgError:
                if attempt == max_attempts:
                    raise
                if base_delay > 0 and max_delay > 0:
                    cap = min(max_delay, base_delay * (2 ** (attempt - 1)))
                    await asyncio.sleep(random.uniform(0.0, cap))
        raise AssertionError(
            "unreachable"
        )  # pragma: no cover - max_attempts >= 1 always exits loop
