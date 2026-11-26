import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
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
from pgdorm.expr import (
    CurrvalRef,
    Delete,
    Insert,
    InsertMany,
    JoinLintError,
    Merge,
    Select,
    Statement,
    Update,
    insert_many,
)
from pgdorm.sql import Sql, quote_ident, render_template
from pgdorm.table import Col, Table

IsolationLevel = Literal["read_committed", "repeatable_read", "serializable"]
RawQueryInput = str | Template | Sql


@dataclass(frozen=True, slots=True)
class ExecutedStmtInfo:
    sql: str
    shape_hash: int
    prepared_hit: bool
    rows: int
    rows_affected: int


@dataclass(frozen=True, slots=True)
class WireFlushInfo:
    wave_index: int
    statements: tuple[ExecutedStmtInfo, ...]
    sync_count: int
    bytes_sent: int
    bytes_recv: int
    wall_us: int


class Trace:
    """Deterministic RTT & SQL statement trace captured directly from Rust `pgdorm-wire`."""

    __slots__ = ("_events", "_recorder")

    def __init__(self, recorder: RustTraceRecorder) -> None:
        self._recorder = recorder
        self._events: list[WireFlushInfo] = []

    def _finalize(self) -> None:
        raw_events = self._recorder.snapshot()
        self._events = [
            WireFlushInfo(
                wave_index=ev["wave_index"],
                statements=tuple(
                    ExecutedStmtInfo(
                        sql=s["sql"],
                        shape_hash=s["shape_hash"],
                        prepared_hit=s["prepared_hit"],
                        rows=s["rows"],
                        rows_affected=s["rows_affected"],
                    )
                    for s in ev["statements"]
                ),
                sync_count=ev["sync_count"],
                bytes_sent=ev["bytes_sent"],
                bytes_recv=ev["bytes_recv"],
                wall_us=ev["wall_us"],
            )
            for ev in raw_events
        ]

    @property
    def events(self) -> list[WireFlushInfo]:
        return self._events

    @property
    def rtts(self) -> int:
        """Exact number of PostgreSQL network round-trips (`Sync` flushes)."""
        return sum(e.sync_count for e in self._events)

    @property
    def statements(self) -> list[ExecutedStmtInfo]:
        return [s for e in self._events for s in e.statements]

    @property
    def statement_count(self) -> int:
        return len(self.statements)

    @property
    def all_prepared_cache_hits(self) -> bool:
        stmts = self.statements
        return bool(stmts) and all(s.prepared_hit for s in stmts)

    def format_report(self) -> str:
        total_us = sum(e.wall_us for e in self._events)
        lines = [
            f"── pgdorm Trace ({self.statement_count} statements, "
            f"{self.rtts} RTTs, {total_us / 1000:.2f} ms) ──"
        ]
        for i, ev in enumerate(self._events, start=1):
            hits = sum(1 for s in ev.statements if s.prepared_hit)
            lines.append(
                f"Flush {i} ({ev.sync_count} RTT | {ev.bytes_sent} B sent / {ev.bytes_recv} B recv "
                f"| prepared hits: {hits}/{len(ev.statements)})"
            )
            for j, st in enumerate(ev.statements, start=1):
                lines.append(f"  [{j}] {st.sql}")
                lines.append(f"      -> {st.rows} rows (affected: {st.rows_affected})")
        return "\n".join(lines)


class ExplainPlan:
    """Structured wrapper over PostgreSQL `EXPLAIN (FORMAT JSON)` output."""

    __slots__ = ("raw_json", "root", "sql")

    def __init__(self, sql: str, raw_json: str) -> None:
        self.sql = sql
        self.raw_json = raw_json
        parsed = json.loads(raw_json)
        self.root: dict[str, Any] = parsed[0]["Plan"]

    def _walk(self, node: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        cur = self.root if node is None else node
        out = [cur]
        for child in cur.get("Plans", ()):
            out.extend(self._walk(child))
        return out

    @property
    def node_types(self) -> list[str]:
        return [str(n["Node Type"]) for n in self._walk()]

    @property
    def index_names(self) -> list[str]:
        return [str(n["Index Name"]) for n in self._walk() if "Index Name" in n]

    @property
    def total_cost(self) -> float:
        return float(self.root.get("Total Cost", 0.0))

    def summary(self) -> str:
        parts: list[str] = []
        for n in self._walk():
            nt = n["Node Type"]
            if "Index Name" in n:
                parts.append(f"{nt} using {n['Index Name']}")
            elif "Relation Name" in n:
                parts.append(f"{nt} on {n['Relation Name']}")
            else:
                parts.append(nt)
        return " -> ".join(parts)

    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None:
        allowed = {t.__pg_table__ for t in except_tables}
        bad = [
            n.get("Relation Name", "<unknown>")
            for n in self._walk()
            if n.get("Node Type") == "Seq Scan" and n.get("Relation Name") not in allowed
        ]
        if bad:
            raise AssertionError(
                f"Unexpected Seq Scan on {bad} for SQL:\n  {self.sql}\nPlan: {self.summary()}"
            )

    def assert_uses_index(self, index_name: str) -> None:
        if index_name not in self.index_names:
            raise AssertionError(
                f"Expected index {index_name!r} to be used, got {self.index_names!r}\n"
                f"SQL: {self.sql}\nPlan: {self.summary()}"
            )


class PipeHandle[RetT]:
    """Typed handle to a statement queued inside `async with db.pipeline() as pipe:`."""

    __slots__ = ("_hydrate_table", "_rows", "_rows_affected", "_table")

    def __init__(self, table: type[Table], *, hydrate_table: bool) -> None:
        self._table = table
        self._hydrate_table = hydrate_table
        self._rows: list[Any] | None = None
        self._rows_affected: int = 0

    def _resolve(self, raw_rows: list[tuple[Any, ...]], rows_affected: int) -> None:
        if self._hydrate_table:
            self._rows = [self._table._from_row(r) for r in raw_rows]
        else:
            self._rows = list(raw_rows)
        self._rows_affected = rows_affected

    def all(self) -> list[RetT]:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet; access handle after `async with`")
        return self._rows

    def one(self) -> RetT:
        rows = self.all()
        if len(rows) != 1:
            raise LookupError(f"Expected exactly 1 row, got {len(rows)}")
        return rows[0]

    @property
    def rows_affected(self) -> int:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet")
        return self._rows_affected


def _should_hydrate_table(stmt: Any) -> bool:
    return bool(getattr(stmt, "_hydrate_table", False))


class Pipeline:
    """1-RTT (or N-wave Wavefront) PostgreSQL Extended Query pipeline batch."""

    __slots__ = ("_commit", "_entries", "_pool", "_rust_exec", "_waves")

    def __init__(
        self,
        pool: Pool,
        rust_exec: RustPool | RustTx,
        *,
        commit: bool = False,
    ) -> None:
        self._pool = pool
        self._rust_exec = rust_exec
        self._commit = commit
        self._entries: list[tuple[RustCompiledQuery, PipeHandle[Any]]] = []
        self._waves: list[Callable[[Pipeline], None]] = []

    @overload
    def add[RetT](self, stmt: Select[RetT]) -> PipeHandle[RetT]: ...

    @overload
    def add[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> PipeHandle[RetT]: ...

    def add(self, stmt: Any) -> PipeHandle[Any]:
        compiled = self._pool._compile(stmt)
        handle: PipeHandle[Any] = PipeHandle(stmt._table, hydrate_table=_should_hydrate_table(stmt))
        self._entries.append((compiled, handle))
        return handle

    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[Col[Any]] = (),
        analyze: bool = True,
    ) -> None:
        for compiled in self._pool._compile_stage_batch(
            table, rows, index_on=index_on, analyze=analyze
        ):
            self._entries.append((compiled, PipeHandle(table, hydrate_table=False)))

    def wave(self, builder: Callable[[Pipeline], None]) -> Callable[[Pipeline], None]:
        """Register a dependent Wavefront wave flushed in 1 RTT after prior handles resolve."""
        self._waves.append(builder)
        return builder

    async def flush(self) -> None:
        """Flush all currently queued statements in 1 PostgreSQL network round-trip."""
        await self._flush_entries(commit=False)

    async def _flush_entries(self, *, commit: bool) -> None:
        if not self._entries:
            if commit and isinstance(self._rust_exec, RustTx):
                await self._rust_exec.commit()
            return
        queries = [q for q, _ in self._entries]
        entries = list(self._entries)
        self._entries.clear()
        if isinstance(self._rust_exec, RustTx):
            results = await self._rust_exec.execute_pipeline(queries, commit=commit)
        else:
            results = await self._rust_exec.execute_pipeline(queries)
        for (_, handle), (raw_rows, rows_affected) in zip(entries, results, strict=True):
            handle._resolve(raw_rows, rows_affected)

    async def _finish(self) -> None:
        wave_idx = 0
        while True:
            is_last_wave = wave_idx >= len(self._waves)
            await self._flush_entries(commit=(self._commit and is_last_wave))
            if is_last_wave:
                break
            builder = self._waves[wave_idx]
            wave_idx += 1
            builder(self)


class Transaction:
    """Pinned PostgreSQL transaction with 0-RTT pipelined `BEGIN`/RLS and guarded savepoints."""

    __slots__ = ("_pool", "_rust")

    def __init__(self, pool: Pool, rust_tx: RustTx) -> None:
        self._pool = pool
        self._rust = rust_tx

    @overload
    async def all[RetT](self, stmt: Select[RetT]) -> list[RetT]: ...

    @overload
    async def all[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> list[RetT]: ...

    async def all(self, stmt: Any) -> list[Any]:
        compiled = self._pool._compile(stmt)
        raw_rows, _ = await self._rust.execute_compiled(compiled)
        if _should_hydrate_table(stmt):
            return [stmt._table._from_row(r) for r in raw_rows]
        return cast(list[Any], raw_rows)

    async def execute(self, stmt: Any) -> int:
        compiled = self._pool._compile(stmt)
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

    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[Col[Any]] = (),
        analyze: bool = True,
    ) -> None:
        queries = self._pool._compile_stage_batch(table, rows, index_on=index_on, analyze=analyze)
        await self._rust.execute_pipeline(queries, commit=False)

    async def query_raw(self, query: RawQueryInput) -> list[tuple[Any, ...]]:
        if isinstance(query, Template):
            compiled = render_template(query, search_path=self._pool._search_path).compile()
            rows, _ = await self._rust.execute_compiled(compiled)
            return rows
        if isinstance(query, Sql):
            rows, _ = await self._rust.execute_compiled(query.compile())
            return rows
        rows, _ = await self._rust.query_raw(dedent(query).strip())
        return rows

    @asynccontextmanager
    async def pipeline(self, *, commit: bool = False) -> AsyncGenerator[Pipeline]:
        """Queue statements (and optional Wavefront waves) inside this pinned transaction.

        With `commit=True`, `BEGIN` + RLS `local_settings` + Wave 1 DML + `COMMIT` are all
        fused into a single 1-RTT network flush!
        """
        pipe = Pipeline(self._pool, self._rust, commit=commit)
        yield pipe
        await pipe._finish()

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[str]:
        """Create an explicit `SAVEPOINT` guarded against PG's 64-SubXact overflow cliff."""
        name = await self._rust.savepoint()
        try:
            yield name
        except BaseException:
            await self._rust.rollback_to_savepoint(name)
            raise
        else:
            await self._rust.release_savepoint(name)


class Pool:
    """Async PostgreSQL 18+ connection pool backed by Rust (`pgdorm-wire`)."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_pool: RustPool, search_path: str | None = None) -> None:
        self._rust = rust_pool
        self._search_path = search_path

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | None = None,
    ) -> Pool:
        rust_pool = await RustPool.connect(dsn, max_size=max_size, search_path=search_path)
        return cls(rust_pool, search_path=search_path)

    @property
    def server_version_num(self) -> int:
        return self._rust.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._rust.is_pg19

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
        return executed

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        for_values: str | None = None,
        default: bool = False,
    ) -> str:
        """Create a child partition of a declaratively partitioned table (`PARTITION OF ...`)."""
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

    def _compile_stage_batch[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[Col[Any]] = (),
        analyze: bool = True,
    ) -> list[RustCompiledQuery]:
        if table.__pg_temp_mode__ is None:
            raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
        init_key = f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ == "delete_rows" else None
        batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
        if rows:
            batch.append(self._compile(insert_many(table, rows)))
        if index_on:
            col_names = [c.name for c in index_on]
            idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
            cols_sql = ", ".join(quote_ident(n) for n in col_names)
            idx_sql = (
                f"CREATE INDEX IF NOT EXISTS {quote_ident(idx_name)} "
                f'ON "pg_temp".{quote_ident(table.__pg_table__)} ({cols_sql})'
            )
            idx_key = (
                f"temp_idx:{table.__pg_table__}:{idx_name}"
                if table.__pg_temp_mode__ == "delete_rows"
                else None
            )
            batch.append(
                RustCompiledQuery.compile_raw(
                    idx_sql, [], [], cache_prepared=False, temp_init_key=idx_key
                )
            )
        if analyze:
            batch.append(
                RustCompiledQuery.compile_raw(
                    f'ANALYZE "pg_temp".{quote_ident(table.__pg_table__)}',
                    [],
                    [],
                    cache_prepared=False,
                )
            )
        return batch

    def _compile(self, stmt: Statement[Any]) -> RustCompiledQuery:
        tbl = stmt._table
        schema = (
            "pg_temp"
            if tbl.__pg_temp_mode__ is not None
            else (tbl.__pg_schema__ or self._search_path)
        )

        if isinstance(stmt, Select):
            if stmt._allow_seq_scan_reason is None:
                for j in stmt._joins:
                    if j.lint_warning is not None:
                        raise JoinLintError(j.lint_warning)
            eff_filter = stmt._filter
            # Auto-scope STI variant queries: `pg.select(CardPayment)` -> `WHERE "kind" = 'card'`
            if tbl.__pg_variant__ is not None and tbl.__pg_sti_root__ is not None:
                disc_name = tbl.__pg_sti_root__.__pg_discriminator_col__
                if disc_name is not None:
                    disc_pred = tbl.__pg_columns__[disc_name] == tbl.__pg_variant__
                    eff_filter = disc_pred if eff_filter is None else (disc_pred & eff_filter)
            cols = (
                list(stmt._columns)
                if stmt._columns is not None
                else [(tbl.__pg_table__, c) for c in tbl.__pg_column_order__]
            )
            joins_spec = (
                [
                    (
                        j.kind,
                        (
                            "pg_temp"
                            if j.target.__pg_temp_mode__ is not None
                            else (j.target.__pg_schema__ or self._search_path)
                        ),
                        j.target.__pg_table__,
                        list(j.using_cols) if j.using_cols is not None else None,
                        list(j.on_pairs) if j.on_pairs is not None else None,
                    )
                    for j in stmt._joins
                ]
                if stmt._joins
                else None
            )
            return RustCompiledQuery.compile_select(
                schema,
                tbl.__pg_table__,
                cols,
                joins_spec,
                eff_filter._rust if eff_filter is not None else None,
                [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
                if stmt._order_by
                else None,
                stmt._limit,
                stmt._tag,
            )

        if isinstance(stmt, Insert):
            inst = stmt._instance
            if inst is None:
                raise ValueError("Insert statement has no .values(...) attached")
            cols: list[str] = []
            vals: list[Any] = []
            types: list[str] = []
            for name in tbl.__pg_column_order__:
                c = tbl.__pg_columns__[name]
                if c.generated is not None:
                    continue
                val = getattr(inst, c.slot_name)
                if isinstance(val, CurrvalRef):
                    ref_schema = val.table.__pg_schema__ or self._search_path
                    if ref_schema is not None:
                        rel = f'"{ref_schema}"."{val.table.__pg_table__}"'
                    else:
                        rel = f'"{val.table.__pg_table__}"'
                    cols.append(c.name)
                    vals.append(f"currval(pg_get_serial_sequence('{rel}', '{val.column}'))")
                    types.append("__sql__")
                    continue
                if val is None and (c.identity or c.default_sql is not None):
                    continue
                cols.append(c.name)
                vals.append(val)
                types.append(c.pg_type)
            returning = [(r.kind, r.column) for r in stmt._returning]
            on_conflict = (
                (stmt._on_conflict[0], list(stmt._on_conflict[1]), stmt._on_conflict[2])
                if stmt._on_conflict is not None
                else None
            )
            return RustCompiledQuery.compile_insert(
                schema,
                tbl.__pg_table__,
                cols,
                vals,
                types,
                returning,
                on_conflict,
                stmt._tag,
            )

        if isinstance(stmt, InsertMany):
            if not stmt._instances:
                raise ValueError("insert_many requires at least 1 row")
            cols = []
            col_types: list[str] = []
            col_arrays: list[list[Any]] = []
            for name in tbl.__pg_column_order__:
                c = tbl.__pg_columns__[name]
                if c.generated is not None:
                    continue
                col_vals = [getattr(inst, c.slot_name) for inst in stmt._instances]
                if all(v is None for v in col_vals) and (c.identity or c.default_sql is not None):
                    continue
                cols.append(c.name)
                col_types.append(c.pg_type)
                col_arrays.append(col_vals)
            returning = [(r.kind, r.column) for r in stmt._returning]
            return RustCompiledQuery.compile_insert_many(
                schema, tbl.__pg_table__, cols, col_types, col_arrays, returning, stmt._tag
            )

        if isinstance(stmt, Update):
            if not stmt._sets:
                raise ValueError("Update statement requires at least one .set(...) field")
            set_cols = [k for k, _ in stmt._sets]
            set_vals = [v for _, v in stmt._sets]
            set_types = [tbl.__pg_columns__[k].pg_type for k in set_cols]
            returning = [(r.kind, r.column) for r in stmt._returning]
            return RustCompiledQuery.compile_update(
                schema,
                tbl.__pg_table__,
                set_cols,
                set_vals,
                set_types,
                stmt._filter._rust if stmt._filter is not None else None,
                returning,
                stmt._tag,
            )

        if isinstance(stmt, Delete):
            returning = [(r.kind, r.column) for r in stmt._returning]
            return RustCompiledQuery.compile_delete(
                schema,
                tbl.__pg_table__,
                stmt._filter._rust if stmt._filter is not None else None,
                returning,
                stmt._tag,
            )

        if isinstance(stmt, Merge):
            if stmt._source is None:
                raise ValueError("Merge statement requires .using(SourceTable)")
            if not stmt._on:
                raise ValueError("Merge statement requires .on(...) join columns")
            src = stmt._source
            src_is_temp = src.__pg_temp_mode__ is not None
            src_schema = None if src_is_temp else (src.__pg_schema__ or self._search_path)
            clauses = [(m, kind, list(pairs)) for m, kind, pairs in stmt._clauses]
            returning = [(r.kind, r.column) for r in stmt._returning]
            return RustCompiledQuery.compile_merge(
                schema,
                tbl.__pg_table__,
                src_schema,
                src.__pg_table__,
                src_is_temp,
                list(stmt._on),
                clauses,
                returning,
                stmt._tag,
            )

        raise TypeError(f"Unsupported statement: {type(stmt)!r}")

    @overload
    async def all[RetT](self, stmt: Select[RetT]) -> list[RetT]: ...

    @overload
    async def all[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> list[RetT]: ...

    async def all(self, stmt: Any) -> list[Any]:
        compiled = self._compile(stmt)
        raw_rows, _ = await self._rust.execute_compiled(compiled)
        if _should_hydrate_table(stmt):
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
        """Record exact PostgreSQL wire flushes (RTTs) and executed SQL inside this block."""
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
        """Queue multiple statements (and optional Wavefront waves) in 1 RTT per wave."""
        pipe = Pipeline(self, self._rust)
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
        """Open a pinned PostgreSQL transaction with 0-RTT pipelined `BEGIN` and RLS settings."""
        settings = list(local_settings.items()) if local_settings else None
        rust_tx = await self._rust.begin(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=settings,
            max_savepoints=max_savepoints,
        )
        tx = Transaction(self, rust_tx)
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
        """Run `fn(tx)` inside a transaction, retrying on SQLSTATE `40001` / `40P01`."""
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
