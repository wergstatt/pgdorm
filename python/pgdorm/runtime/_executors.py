import inspect
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import TracebackType
from typing import Literal, Protocol, Self, cast, overload
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import (
    ArrowStream,
    RustCompiledDdl,
    RustCompiledQuery,
    RustExpr,
    RustPgType,
    RustPool,
    RustRowStream,
    RustSession,
    RustTx,
)
from pgdorm.model import (
    ColBase,
    Create,
    Expr,
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    Patch,
    PgValue,
    QueryBuildError,
    SchemaLintError,
    Table,
    xmin,
)
from pgdorm.query import (
    CompiledQuery,
    CopyOnError,
    Executable,
    HydrationTarget,
    PoolMode,
    QueryRow,
    ReadQuery,
    Select,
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
from pgdorm.query import insert as build_insert
from pgdorm.query import insert_many as build_insert_many
from pgdorm.query import select as build_select
from pgdorm.runtime._pipeline import Pipeline


class ArrowStreamExportable(Protocol):
    # typing-boundary: Arrow C Stream PyCapsule protocol uses untyped PyCapsule objects
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...


type IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]


_GET_TEMPLATE_CACHE: WeakKeyDictionary[
    type[Table], tuple[ColBase, dict[str | None, RustCompiledQuery]]
] = WeakKeyDictionary()


def _get_template_for[T: Table](
    table: type[T], search_path: str | None
) -> tuple[ColBase, RustCompiledQuery]:
    entry = _GET_TEMPLATE_CACHE.get(table)
    if entry is None:
        pk_cols = [c for c in table.__pg_columns__.values() if c.primary_key]
        if len(pk_cols) != 1:
            raise QueryBuildError(
                f"{table.__name__} has {len(pk_cols)} primary key columns; "
                "get() requires a single-column primary key"
            )
        entry = (pk_cols[0], {})
        _GET_TEMPLATE_CACHE[table] = entry
    pk_col, by_schema = entry
    tmpl = by_schema.get(search_path)
    if tmpl is None:
        pred: Expr[bool] = Expr(
            RustExpr.binary(pk_col._rust_col(), "=", RustExpr.param_slot("pk", pk_col.rust_pg_type))
        )
        tmpl = compile_statement(build_select(table).where(pred), search_path=search_path)
        by_schema[search_path] = tmpl
    return pk_col, tmpl


class _PipelineContext(AbstractAsyncContextManager[Pipeline]):
    """Slotted async context manager avoiding `@asynccontextmanager` generator overhead."""

    __slots__ = ("_commit", "_owner_tx", "_pipe")

    def __init__(self, pipe: Pipeline, *, owner_tx: Transaction | None = None) -> None:
        self._pipe = pipe
        self._owner_tx = owner_tx
        self._commit = pipe._commit

    async def __aenter__(self) -> Pipeline:
        return self._pipe

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            await self._pipe._finish()
            if self._commit and self._owner_tx is not None:
                self._owner_tx._committed = True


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
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        return cast(list[RetT], batch)

    async def aclose(self) -> None:
        rust, self._rust = self._rust, None
        if rust is not None:
            await rust.close()
        cb, self._close_cb = self._close_cb, None
        if cb is not None:
            await cb()


class _ReadExecutor:
    """Read-only typed query surface shared by pools and transactions."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None

    def _compile(self, stmt: Executable[object]) -> RustCompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    def compile(self, stmt: Executable[object]) -> CompiledQuery:
        return compile_query(stmt, search_path=self._search_path)

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> Sequence[object]:
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydrate_cls)
        return rows

    async def _run_read_json(self, compiled: RustCompiledQuery, *, single_object: bool) -> bytes:
        return await self._rust.execute_json(compiled, single_object=single_object)

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        return await self._rust.execute_arrow(compiled)

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> ArrowStream:
        return await self._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    async def _fetch_compiled[RetT](
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> list[RetT]:
        rows = await self._run_read_compiled(compiled, hydrate_cls=hydrate_cls)
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        return cast(list[RetT], rows)

    async def _exec_all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        compiled = self._compile(stmt)
        return await self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt))

    async def _exec_one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        rows = await self._exec_all(stmt)
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    async def _exec_json(self, stmt: Executable[object], *, single_object: bool) -> bytes:
        return await self._run_read_json(self._compile(stmt), single_object=single_object)

    async def _exec_arrow(self, stmt: Executable[object]) -> ArrowStream:
        return await self._run_read_arrow(self._compile(stmt))

    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT:
        return _pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def get[T: Table](self, table: type[T], pk_value: PgValue) -> T | None:
        """Fetch a single row by its single-column primary key in 1 RTT (ER3)."""
        pk_col, tmpl = _get_template_for(table, self._search_path)
        compiled = tmpl.bind_slots({"pk": pk_col._bind_value(pk_value)})
        rows: list[T] = await self._fetch_compiled(compiled, hydrate_cls=table)
        return rows[0] if rows else None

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

    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]:
        """Stream hydrated batches incrementally while preserving `Execute { max_rows: 0 }`."""
        compiled = self._compile(stmt)
        return self._stream_compiled(
            compiled, batch_size=batch_size, hydrate_cls=hydration_target(stmt)
        )

    async def json(self, stmt: ReadQuery[object]) -> bytes:
        """Encode query results directly from PG binary wire to UTF-8 JSON bytes in Rust."""
        return await self._exec_json(stmt, single_object=False)

    async def json_one(self, stmt: ReadQuery[object]) -> bytes:
        """Encode a single-row query result directly from PG binary wire to UTF-8 JSON bytes."""
        return await self._exec_json(stmt, single_object=True)

    async def arrow(self, stmt: ReadQuery[object]) -> ArrowStream:
        return await self._exec_arrow(stmt)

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

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return _pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def json(self, stmt: Executable[object]) -> bytes:
        return await self._exec_json(stmt, single_object=False)

    async def json_one(self, stmt: Executable[object]) -> bytes:
        return await self._exec_json(stmt, single_object=True)

    async def arrow(self, stmt: Executable[object]) -> ArrowStream:
        return await self._exec_arrow(stmt)

    async def notify(self, channel: str, payload: str = "") -> None:
        compiled = self._compile(select_expr(func("pg_notify", channel, payload)))
        await self._rust.execute_compiled(compiled)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = self._compile(stmt)
        _, rows_affected = await self._rust.execute_compiled(compiled)
        return rows_affected

    async def insert[T: Table](self, row: T | Create[T]) -> T:
        """Insert a single row and return the hydrated model via `RETURNING` in 1 RTT (ER3)."""
        tbl: type[T] = row.target if isinstance(row, Create) else type(row)
        return await self.one(build_insert(tbl).values(row).returning(tbl))

    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]:
        """Bulk-insert rows via `UNNEST ... WITH ORDINALITY` and return hydrated models in 1 RTT."""
        if not rows:
            return []
        tbl = type(rows[0])
        return await self.all(build_insert_many(tbl, rows).returning(tbl))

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
            pred = pred & pk_col._eq_raw(getattr(instance, pk_col.slot_name))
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
            table, columns=columns, on_error=on_error, search_path=self._search_path
        )
        return await self._rust.copy_from_arrow(
            copy_sql, col_types, source, text_format=text_format, requires_pg19=requires_pg19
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
    """Read-write transaction with DML, staging, savepoints, on_commit hooks, and pipelines."""

    __slots__ = ("_committed", "_on_commit_callbacks")

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = "direct",
    ) -> None:
        super().__init__(rust_tx, search_path=search_path, pool_mode=pool_mode)
        self._committed = False
        self._on_commit_callbacks: list[Callable[[], object]] = []

    def on_commit(self, callback: Callable[[], object]) -> None:
        """Register a sync or async callback invoked after the outermost transaction commits."""
        self._on_commit_callbacks.append(callback)

    async def _run_on_commit(self) -> None:
        callbacks, self._on_commit_callbacks = list(self._on_commit_callbacks), []
        for cb in callbacks:
            if inspect.isawaitable(res := cb()):
                await res

    def _clear_on_commit(self) -> None:
        self._on_commit_callbacks.clear()

    async def advisory_xact_lock(self, key: str) -> None:
        """Acquire a transaction-scoped PostgreSQL advisory lock (PgBouncer-safe)."""
        compiled = self._compile(select_expr(func("pg_advisory_xact_lock", func("hashtext", key))))
        await self._rust.execute_compiled(compiled)

    @overload
    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[False] = False,
    ) -> None: ...

    @overload
    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> None: ...

    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> None:
        queries = compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            index_on=index_on,
            analyze=analyze,
            by_name=by_name,
            exclude=exclude,
        )
        await self._rust.execute_pipeline(queries, commit=False)

    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[Pipeline]:
        pipe = Pipeline(
            self._rust, search_path=self._search_path, pool_mode=self._pool_mode, commit=commit
        )
        return _PipelineContext(pipe, owner_tx=self)

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[str]:
        mark = len(self._on_commit_callbacks)
        name = await self._rust.savepoint()
        try:
            yield name
        except BaseException:
            del self._on_commit_callbacks[mark:]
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

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        return cast(list[RetT], rows)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        _, affected = await self._rust.execute_compiled(compiled)
        return affected

    async def set_config(self, setting: str, value: str) -> None:
        """Apply a session-scoped GUC setting once when a physical connection opens."""
        args = [
            RustExpr.param(setting, "text"),
            RustExpr.param(value, "text"),
            RustExpr.param(False, "bool"),
        ]
        await self.execute(select_expr(Expr(RustExpr.func("set_config", args))))
