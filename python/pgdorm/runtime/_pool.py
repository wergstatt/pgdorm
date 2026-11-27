from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from string.templatelib import Template
from textwrap import dedent
from typing import Any, Literal, Self, overload

from pgdorm._pgdorm import (
    ArrowStream,
    RetryablePgError,
    RustCompiledQuery,
    RustPool,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.query import (
    CompiledQuery,
    CopyOnError,
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    LateralJsonb,
    Merge,
    PoolMode,
    Select,
    SetOp,
    Sql,
    Statement,
    Update,
    WithQuery,
    compile_copy_from,
    compile_copy_to,
    compile_create_partition,
    compile_stage_batch,
    compile_statement,
    compile_type_table_seed,
    render_template,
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
from pgdorm.schema import Col, Table

IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]
RawQueryInput = str | Template | Sql


class _QueryExecutor:
    """Shared typed query execution & hydration mixin for `Pool` and `Transaction`."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None

    def _compile(
        self, stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb
    ) -> RustCompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    def compile(
        self, stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb | Template | Sql
    ) -> CompiledQuery:
        return compile_query(stmt, search_path=self._search_path)

    @overload
    async def all[RetT](self, stmt: Select[RetT]) -> list[RetT]: ...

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
        hydrate_cls = stmt._table if getattr(stmt, "_hydrate_table", False) else None
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydrate_cls)
        return rows

    async def json(self, stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb) -> bytes:
        """Encode query results directly from PG binary wire to UTF-8 JSON bytes in Rust."""
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=False)

    async def json_one(self, stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb) -> bytes:
        """Encode a single-row query result directly from PG binary wire to UTF-8 JSON bytes."""
        compiled = self._compile(stmt)
        return await self._rust.execute_json(compiled, single_object=True)

    async def notify(self, channel: str, payload: str = "") -> None:
        compiled = RustCompiledQuery.compile_raw(
            "SELECT pg_notify($1, $2)",
            [channel, payload],
            ["text", "text"],
            cache_prepared=True,
        )
        await self._rust.execute_compiled(compiled)

    async def execute(self, stmt: Any) -> int:
        compiled = self._compile(stmt)
        _, rows_affected = await self._rust.execute_compiled(compiled)
        return rows_affected

    async def arrow(self, stmt: Statement[Any]) -> ArrowStream:
        compiled = self._compile(stmt)
        return await self._rust.execute_arrow(compiled)

    async def copy_to_arrow(
        self,
        source: type[Table] | Select[Any],
        *,
        batch_size: int = 65_536,
    ) -> ArrowStream:
        copy_sql, col_specs = compile_copy_to(source, search_path=self._search_path)
        return await self._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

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

    @overload
    async def one[RetT](self, stmt: Select[RetT]) -> RetT: ...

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
        rows = await self.all(stmt)
        if len(rows) != 1:
            raise LookupError(f"Expected exactly 1 row, got {len(rows)}")
        return rows[0]

    async def one_or_none[T: Table](self, stmt: Select[T] | Insert[T, T]) -> T | None:
        rows: list[T] = await self.all(stmt)
        if len(rows) > 1:
            raise LookupError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    async def query_raw(self, query: RawQueryInput) -> list[tuple[Any, ...]]:
        match query:
            case Template():
                compiled = render_template(query, search_path=self._search_path).compile()
                rows, _ = await self._rust.execute_compiled(compiled)
            case Sql():
                rows, _ = await self._rust.execute_compiled(query.compile())
            case str():
                rows, _ = await self._rust.query_raw(dedent(query).strip())
        return rows


class Transaction(_QueryExecutor):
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


class Pool(_QueryExecutor):
    __slots__ = ("_pool_mode", "_rust", "_search_path")

    def __init__(
        self,
        rust_pool: RustPool,
        search_path: str | None = None,
        *,
        pool_mode: PoolMode = "direct",
    ) -> None:
        self._rust: RustPool = rust_pool
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | None = None,
        pool_mode: PoolMode = "direct",
        prepared_statements: bool = True,
        telemetry: TelemetryHook | None = None,
    ) -> Pool:
        rust_pool = await RustPool.connect(
            dsn,
            max_size=max_size,
            search_path=search_path,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
        )
        pool = cls(rust_pool, search_path=search_path, pool_mode=pool_mode)
        if telemetry is not None:
            pool.set_telemetry(telemetry)
        return pool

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
        self._rust.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def create_all(self, *tables: type[Table]) -> list[str]:
        executed: list[str] = []
        for tbl in tables:
            stmts = await self._rust.create_table(
                tbl._to_ir_spec(),
                schema_override=self._search_path,
            )
            executed.extend(stmts)
            if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
                seed_sql, compiled = compile_type_table_seed(tbl, search_path=self._search_path)
                await self._rust.execute_compiled(compiled)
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
        sql = compile_create_partition(
            parent,
            name=name,
            for_values=for_values,
            default=default,
            search_path=self._search_path,
        )
        await self._rust.execute_raw(sql)
        return sql

    async def execute_raw(self, query: RawQueryInput) -> None:
        match query:
            case Template():
                rendered = render_template(query, search_path=self._search_path)
                if rendered.params:
                    await self._rust.execute_compiled(rendered.compile())
                else:
                    await self._rust.execute_raw(rendered.text)
            case Sql():
                if query.params:
                    await self._rust.execute_compiled(query.compile())
                else:
                    await self._rust.execute_raw(query.text)
            case str():
                await self._rust.execute_raw(dedent(query).strip())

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
    async def listen(self, *channels: str) -> AsyncGenerator[Listener]:
        if not channels:
            raise ValueError("listen() requires at least one channel name")
        rust_listener = await self._rust.listen(list(channels))
        listener = Listener(rust_listener)
        try:
            yield listener
        finally:
            await listener.close()

    async def split_load[ParentT: Table](
        self,
        parent_stmt: Select[ParentT],
        *,
        relations: Sequence[SplitRelation],
        dedup: bool = True,
    ) -> SplitResult[ParentT]:
        """Load parents + N child collections under REPEATABLE READ in 2 total RTTs."""
        async with self.transaction(isolation="repeatable_read", read_only=True) as tx:
            parents = await tx.all(parent_stmt)
            if not parents or not relations:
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

    @asynccontextmanager
    async def pipeline(self) -> AsyncGenerator[Pipeline]:
        pipe = Pipeline(self._rust, search_path=self._search_path, pool_mode=self._pool_mode)
        yield pipe
        await pipe._finish()

    @asynccontextmanager
    async def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> AsyncGenerator[Transaction]:
        settings = list(local_settings.items()) if local_settings else None
        rust_tx = await self._rust.begin(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=settings,
            max_savepoints=max_savepoints,
        )
        tx = Transaction(rust_tx, search_path=self._search_path, pool_mode=self._pool_mode)
        try:
            yield tx
        except BaseException:
            await rust_tx.rollback()
            raise
        else:
            await rust_tx.commit()

    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        max_attempts: int = 3,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: Mapping[str, str] | None = None,
        max_savepoints: int = 64,
    ) -> R:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        for attempt in range(1, max_attempts + 1):
            try:
                async with self.transaction(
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
        raise AssertionError("unreachable")
