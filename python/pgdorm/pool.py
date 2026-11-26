"""Async PostgreSQL Pool, 1-RTT Pipeline, WireObserver Trace, and EXPLAIN Plan assertions."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast, overload

from pgdorm._pgdorm import RustCompiledQuery, RustPool, RustTraceRecorder
from pgdorm.expr import Delete, Insert, InsertMany, Select, Statement, Update
from pgdorm.table import Table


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
    if isinstance(stmt, Select):
        return True
    return bool(getattr(stmt, "_hydrate_table", False))


class Pipeline:
    """1-RTT PostgreSQL Extended Query pipeline batch."""

    __slots__ = ("_entries", "_pool")

    def __init__(self, pool: Pool) -> None:
        self._pool = pool
        self._entries: list[tuple[RustCompiledQuery, PipeHandle[Any]]] = []

    def add(self, stmt: Any) -> PipeHandle[Any]:
        compiled = self._pool._compile(stmt)
        handle: PipeHandle[Any] = PipeHandle(stmt._table, hydrate_table=_should_hydrate_table(stmt))
        self._entries.append((compiled, handle))
        return handle

    async def flush(self) -> None:
        if not self._entries:
            return
        queries = [q for q, _ in self._entries]
        results = await self._pool._rust.execute_pipeline(queries)
        for (_, handle), (raw_rows, rows_affected) in zip(self._entries, results, strict=True):
            handle._resolve(raw_rows, rows_affected)
        self._entries.clear()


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

    async def create_all(self, *tables: type[Table]) -> list[str]:
        executed: list[str] = []
        for tbl in tables:
            stmts = await self._rust.create_table(
                tbl._to_ir_spec(),
                schema_override=self._search_path,
            )
            executed.extend(stmts)
        return executed

    async def execute_raw(self, sql: str) -> None:
        await self._rust.execute_raw(sql)

    def _compile(self, stmt: Statement[Any]) -> RustCompiledQuery:
        tbl = stmt._table
        schema = tbl.__pg_schema__ or self._search_path

        if isinstance(stmt, Select):
            return RustCompiledQuery.compile_select(
                schema,
                tbl.__pg_table__,
                list(tbl.__pg_column_order__),
                stmt._filter._rust if stmt._filter is not None else None,
                [(o.column, o.descending, o.nulls_last) for o in stmt._order_by]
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

        raise TypeError(f"Unsupported statement: {type(stmt)!r}")

    @overload
    async def all[T: Table](self, stmt: Select[T]) -> list[T]: ...

    @overload
    async def all[RetT](
        self,
        stmt: Insert[Any, RetT] | InsertMany[Any, RetT] | Update[Any, RetT] | Delete[Any, RetT],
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
    async def one[T: Table](self, stmt: Select[T]) -> T: ...

    @overload
    async def one[RetT](
        self,
        stmt: Insert[Any, RetT] | InsertMany[Any, RetT] | Update[Any, RetT] | Delete[Any, RetT],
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
        """Queue multiple statements and flush them in 1 PostgreSQL network round-trip."""
        pipe = Pipeline(self)
        yield pipe
        await pipe.flush()
