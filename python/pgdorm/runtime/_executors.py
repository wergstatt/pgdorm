from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Literal, Protocol, Self, cast, overload

from pgdorm._pgdorm import (
    ArrowStream,
    RustCompiledDdl,
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustSession,
    RustTx,
)
from pgdorm.query import (
    BoundQuery,
    CompilableStatement,
    CompiledQuery,
    CopyOnError,
    DmlStatement,
    HydrationTarget,
    Insert,
    LateralJsonb,
    NestedRecords,
    PoolMode,
    QueryRow,
    ResultRow,
    Select,
    SetOp,
    Statement,
    WithQuery,
    compile_copy_from,
    compile_copy_to,
    compile_stage_batch,
    compile_statement,
    func,
    hydration_target,
    select_expr,
    update,
)
from pgdorm.query import compile as compile_query
from pgdorm.runtime._pipeline import Pipeline
from pgdorm.schema import (
    ColBase,
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    Patch,
    SchemaLintError,
    Table,
    xmin,
)


class ArrowStreamExportable(Protocol):
    # typing-boundary: Arrow C Stream PyCapsule protocol uses untyped PyCapsule objects
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...


IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]
type _ReadQuery[RetT, P: Table = Table, C: Table = Table] = (
    Select[RetT] | BoundQuery[RetT] | SetOp | WithQuery | LateralJsonb | NestedRecords[P, C]
)
type _RawRow = QueryRow | tuple[Table, list[Table]]


def _pick_one[R](rows: Sequence[R]) -> R:
    if not rows:
        raise NoResultError("Expected exactly 1 row, got 0")
    if len(rows) > 1:
        raise MultipleResultsError(f"Expected exactly 1 row, got {len(rows)}")
    return rows[0]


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
        return cast(list[RetT], batch)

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

    def _compile[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> RustCompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    def compile[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> CompiledQuery:
        return compile_query(stmt, search_path=self._search_path)

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> list[_RawRow]:
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydrate_cls)
        return cast(list[_RawRow], rows)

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
    async def all(self, stmt: SetOp | WithQuery | LateralJsonb) -> list[ResultRow]: ...

    async def all[RetT, P: Table, C: Table](
        self, stmt: _ReadQuery[RetT, P, C]
    ) -> list[RetT] | list[tuple[P, list[C]]] | list[ResultRow]:
        compiled = self._compile(stmt)
        rows = await self._run_read_compiled(compiled, hydrate_cls=hydration_target(stmt))
        return cast(list[RetT] | list[tuple[P, list[C]]] | list[ResultRow], rows)

    @overload
    async def one[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> RetT: ...

    @overload
    async def one(self, stmt: SetOp | WithQuery | LateralJsonb) -> ResultRow: ...

    async def one[RetT](
        self, stmt: Select[RetT] | BoundQuery[RetT] | SetOp | WithQuery | LateralJsonb
    ) -> RetT | ResultRow:
        compiled = self._compile(stmt)
        rows = cast(
            list[RetT | ResultRow],
            await self._run_read_compiled(compiled, hydrate_cls=hydration_target(stmt)),
        )
        return _pick_one(rows)

    async def one_or_none[T: Table](self, stmt: Select[T] | BoundQuery[T]) -> T | None:
        return await self._one_or_none_impl(stmt)

    async def _one_or_none_impl[T: Table](
        self, stmt: Select[T] | Insert[T, T] | BoundQuery[T]
    ) -> T | None:
        compiled = self._compile(stmt)
        rows = await self._run_read_compiled(compiled, hydrate_cls=hydration_target(stmt))
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return cast(T, rows[0]) if rows else None

    def _stream_compiled[RetT](
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: HydrationTarget,
    ) -> RowStream[RetT]:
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
    ) -> RowStream[ResultRow]: ...

    def stream[RetT](
        self,
        stmt: Select[RetT] | BoundQuery[RetT] | SetOp | WithQuery | LateralJsonb,
        *,
        batch_size: int = 1000,
    ) -> RowStream[RetT] | RowStream[ResultRow]:
        """Stream hydrated batches incrementally while preserving `Execute { max_rows: 0 }`."""
        compiled = self._compile(stmt)
        return self._stream_compiled(
            compiled, batch_size=batch_size, hydrate_cls=hydration_target(stmt)
        )

    async def json[RetT](
        self, stmt: Select[RetT] | BoundQuery[RetT] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        """Encode query results directly from PG binary wire to UTF-8 JSON bytes in Rust."""
        compiled = self._compile(stmt)
        return await self._run_read_json(compiled, single_object=False)

    async def json_one[RetT](
        self, stmt: Select[RetT] | BoundQuery[RetT] | SetOp | WithQuery | LateralJsonb
    ) -> bytes:
        """Encode a single-row query result directly from PG binary wire to UTF-8 JSON bytes."""
        compiled = self._compile(stmt)
        return await self._run_read_json(compiled, single_object=True)

    async def arrow[RetT](
        self, stmt: Select[RetT] | SetOp | WithQuery | LateralJsonb
    ) -> ArrowStream:
        compiled = self._compile(stmt)
        return await self._run_read_arrow(compiled)

    async def copy_to_arrow(
        self,
        source: type[Table] | Select[QueryRow],
        *,
        batch_size: int = 65_536,
    ) -> ArrowStream:
        copy_sql, col_specs = compile_copy_to(source, search_path=self._search_path)
        return await self._run_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)


class _WriteExecutor(_ReadExecutor):
    """Read-write typed query execution mixin for `Pool` and `Transaction`."""

    __slots__ = ()

    async def _exec_all[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> list[RetT] | list[tuple[P, list[C]]] | list[ResultRow]:
        compiled = self._compile(stmt)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        return cast(list[RetT] | list[tuple[P, list[C]]] | list[ResultRow], rows)

    @overload
    async def all[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> list[RetT]: ...

    @overload
    async def all[ParentT: Table, ChildT: Table](
        self, stmt: NestedRecords[ParentT, ChildT]
    ) -> list[tuple[ParentT, list[ChildT]]]: ...

    @overload
    async def all(self, stmt: SetOp | WithQuery | LateralJsonb) -> list[ResultRow]: ...

    @overload
    async def all[T: Table, S: Table, RetT](self, stmt: DmlStatement[T, S, RetT]) -> list[RetT]: ...

    async def all[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> list[RetT] | list[tuple[P, list[C]]] | list[ResultRow]:
        return await self._exec_all(stmt)

    @overload
    async def one[RetT](self, stmt: Select[RetT] | BoundQuery[RetT]) -> RetT: ...

    @overload
    async def one(self, stmt: SetOp | WithQuery | LateralJsonb) -> ResultRow: ...

    @overload
    async def one[T: Table, S: Table, RetT](self, stmt: DmlStatement[T, S, RetT]) -> RetT: ...

    async def one[T: Table, S: Table, RetT](
        self, stmt: CompilableStatement[T, S, RetT]
    ) -> RetT | ResultRow:
        rows = cast(Sequence[RetT | ResultRow], await self._exec_all(stmt))
        return _pick_one(rows)

    async def one_or_none[T: Table](
        self, stmt: Select[T] | Insert[T, T] | BoundQuery[T]
    ) -> T | None:
        rows = cast(list[T], await self._exec_all(stmt))
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    async def json[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> bytes:
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=False)

    async def json_one[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> bytes:
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=True)

    async def arrow[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> ArrowStream:
        compiled = self._compile(stmt)
        return await self._rust.execute_arrow(compiled)

    async def notify(self, channel: str, payload: str = "") -> None:
        compiled = self._compile(select_expr(func("pg_notify", channel, payload)))
        await self._rust.execute_compiled(compiled)

    async def execute[T: Table, S: Table, RetT, P: Table, C: Table](
        self, stmt: CompilableStatement[T, S, RetT, P, C]
    ) -> int:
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
        source: ArrowStreamExportable,
        *,
        columns: Sequence[ColBase] | None = None,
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
        index_on: Sequence[ColBase] = (),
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

    async def all[T: Table, S: Table, RetT](self, stmt: Statement[T, S, RetT]) -> list[RetT]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        return cast(list[RetT], rows)

    async def execute[T: Table, S: Table, RetT](self, stmt: Statement[T, S, RetT]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        _, affected = await self._rust.execute_compiled(compiled)
        return affected
