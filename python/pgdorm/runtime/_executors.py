from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Literal, Self, overload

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
