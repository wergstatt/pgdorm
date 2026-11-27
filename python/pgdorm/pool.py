from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from string.templatelib import Template
from textwrap import dedent
from typing import Any, Literal, Self, cast, overload

from pgdorm._pgdorm import (
    RetryablePgError,
    RustCompiledQuery,
    RustPool,
    RustTraceRecorder,
    RustTx,
)
from pgdorm.columns import Col
from pgdorm.compile import PoolMode, compile_stage_batch, compile_statement
from pgdorm.pipeline import Pipeline
from pgdorm.queries import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Merge,
    Select,
    Statement,
    Update,
)
from pgdorm.sql import Sql, quote_ident, render_template
from pgdorm.table import Table
from pgdorm.trace import ExplainPlan, Trace

IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]
RawQueryInput = str | Template | Sql


class _QueryExecutor:
    """Shared typed query execution & hydration mixin for `Pool` and `Transaction`."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None

    def _compile(self, stmt: Statement[Any]) -> RustCompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    @overload
    async def all[RetT](self, stmt: Select[RetT]) -> list[RetT]: ...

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
        raw_rows, _ = await self._rust.execute_compiled(compiled)
        if getattr(stmt, "_hydrate_table", False):
            return [stmt._table._from_row(r) for r in raw_rows]
        return cast(list[Any], raw_rows)

    async def execute(self, stmt: Any) -> int:
        compiled = self._compile(stmt)
        _, rows_affected = await self._rust.execute_compiled(compiled)
        return rows_affected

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
        if isinstance(query, Template):
            compiled = render_template(query, search_path=self._search_path).compile()
            rows, _ = await self._rust.execute_compiled(compiled)
            return rows
        if isinstance(query, Sql):
            rows, _ = await self._rust.execute_compiled(query.compile())
            return rows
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
    ) -> Pool:
        rust_pool = await RustPool.connect(
            dsn,
            max_size=max_size,
            search_path=search_path,
            pool_mode=pool_mode,
            prepared_statements=prepared_statements,
        )
        return cls(rust_pool, search_path=search_path, pool_mode=pool_mode)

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
                seed_sql = await self._seed_type_table(tbl)
                executed.append(seed_sql)
        return executed

    async def _seed_type_table(self, tbl: type[Table]) -> str:
        pk_name = f"{tbl.__pg_table__}_id"
        pk_col = tbl.__pg_columns__[pk_name]
        schema = tbl.__pg_schema__ or self._search_path
        q_table = (
            f"{quote_ident(schema)}.{quote_ident(tbl.__pg_table__)}"
            if schema is not None
            else quote_ident(tbl.__pg_table__)
        )
        vals: list[Any] = []
        types: list[str] = []
        row_placeholders: list[str] = []
        for member, code_str in tbl.__pg_type_seeds__:
            vals.extend((member, code_str))
            types.extend((pk_col.pg_type, "text"))
            row_placeholders.append(f"(${len(vals) - 1}, ${len(vals)})")
        q_pk = quote_ident(pk_name)
        sql = (
            f'INSERT INTO {q_table} ({q_pk}, "code")\n'
            f"VALUES {', '.join(row_placeholders)}\n"
            f'ON CONFLICT ({q_pk}) DO UPDATE SET "code" = EXCLUDED."code"'
        )
        compiled = RustCompiledQuery.compile_raw(sql, vals, types, cache_prepared=False)
        await self._rust.execute_compiled(compiled)
        return sql

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        schema = parent.__pg_schema__ or self._search_path
        parent_ref = (
            f"{quote_ident(schema)}.{quote_ident(parent.__pg_table__)}"
            if schema is not None
            else quote_ident(parent.__pg_table__)
        )
        part_ref = (
            f"{quote_ident(schema)}.{quote_ident(name)}"
            if schema is not None
            else quote_ident(name)
        )
        if default:
            clause = "DEFAULT"
        elif for_values is not None:
            clause = f"FOR VALUES {for_values}"
        else:
            raise ValueError("create_partition requires either `for_values=...` or `default=True`")
        sql = f"CREATE TABLE IF NOT EXISTS {part_ref} PARTITION OF {parent_ref} {clause}"
        await self._rust.execute_raw(sql)
        return sql

    async def execute_raw(self, query: RawQueryInput) -> None:
        if isinstance(query, Template):
            rendered = render_template(query, search_path=self._search_path)
            if rendered.params:
                await self._rust.execute_compiled(rendered.compile())
            else:
                await self._rust.execute_raw(rendered.text)
            return
        if isinstance(query, Sql):
            if query.params:
                await self._rust.execute_compiled(query.compile())
            else:
                await self._rust.execute_raw(query.text)
            return
        await self._rust.execute_raw(dedent(query).strip())

    async def explain(
        self,
        stmt: Statement[Any],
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
