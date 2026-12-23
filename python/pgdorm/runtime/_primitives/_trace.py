"""Wire trace recorder, flush telemetry events, and N+1 detection."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import groupby
from typing import Protocol, runtime_checkable

from pgdorm._pgdorm import (
    RustExecutedStmt,
    RustPool,
    RustTraceRecorder,
    RustWireFlush,
)

_ACTIVE_TRACES: ContextVar[tuple[RustTraceRecorder, ...]] = ContextVar(
    "_pgdorm_active_traces", default=()
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ExecutedStmtInfo:
    sql: str
    shape_hash: int
    prepared_hit: bool
    rows: int
    rows_affected: int
    op_tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class WireFlushInfo:
    wave_index: int
    statements: tuple[ExecutedStmtInfo, ...]
    sync_count: int
    bytes_sent: int
    bytes_recv: int
    wall_us: int
    pool_wait_us: int = 0
    error_sqlstate: str | None = None
    error_message: str | None = None


def wire_flush_from_raw(ev: RustWireFlush) -> WireFlushInfo:
    raw_stmts: list[RustExecutedStmt] = ev.statements
    return WireFlushInfo(
        wave_index=ev.wave_index,
        statements=tuple(
            ExecutedStmtInfo(
                sql=s.sql,
                op_tag=s.op_tag,
                shape_hash=s.shape_hash,
                prepared_hit=s.prepared_hit,
                rows=s.rows,
                rows_affected=s.rows_affected,
            )
            for s in raw_stmts
        ),
        sync_count=ev.sync_count,
        bytes_sent=ev.bytes_sent,
        bytes_recv=ev.bytes_recv,
        wall_us=ev.wall_us,
        pool_wait_us=ev.pool_wait_us,
        error_sqlstate=ev.error_sqlstate,
        error_message=ev.error_message,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class NPlusOnePattern:
    count: int
    shape_hash: int
    op_tag: str | None
    sql: str


class Trace:
    __slots__ = ("_events", "_recorder")

    def __init__(self, recorder: RustTraceRecorder) -> None:
        self._recorder = recorder
        self._events: list[WireFlushInfo] = []

    def _finalize(self) -> None:
        self._events = [wire_flush_from_raw(ev) for ev in self._recorder.snapshot()]

    @property
    def events(self) -> list[WireFlushInfo]:
        return self._events

    @property
    def rtts(self) -> int:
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

    def n_plus_1_patterns(self, *, threshold: int = 3) -> list[NPlusOnePattern]:
        """Detect `>= threshold` consecutive 1-statement flushes sharing the same `shape_hash`."""
        if threshold < 2:
            raise ValueError("threshold must be >= 2")
        patterns: list[NPlusOnePattern] = []
        for shape, grp in groupby(
            self._events,
            key=lambda ev: (
                ev.statements[0].shape_hash
                if len(ev.statements) == 1 and ev.statements[0].shape_hash != 0
                else None
            ),
        ):
            if shape is not None and len(items := list(grp)) >= threshold:
                first = items[0].statements[0]
                patterns.append(
                    NPlusOnePattern(
                        count=len(items), shape_hash=shape, op_tag=first.op_tag, sql=first.sql
                    )
                )
        return patterns

    def assert_no_n_plus_1(self, *, threshold: int = 3) -> None:
        if patterns := self.n_plus_1_patterns(threshold=threshold):
            details = "; ".join(f"{p.count}x {p.op_tag or p.sql.splitlines()[0]}" for p in patterns)
            msg = (
                f"Detected N+1 query pattern ({details}). "
                "Use pool.pipeline(), Select.include(...), or col.in_any(...) (= ANY($1))."
            )
            raise AssertionError(msg)

    def format_report(self) -> str:
        total_us = sum(e.wall_us for e in self._events)
        lines = [
            f"── pgdorm Trace ({self.statement_count} statements, "
            f"{self.rtts} RTTs, {total_us / 1000:.2f} ms) ──"
        ]
        for i, ev in enumerate(self._events, start=1):
            hits = sum(s.prepared_hit for s in ev.statements)
            lines.append(
                f"Flush {i} ({ev.sync_count} RTT | {ev.bytes_sent} B sent / {ev.bytes_recv} B recv "
                f"| prepared hits: {hits}/{len(ev.statements)})"
            )
            for j, st in enumerate(ev.statements, start=1):
                lines.extend(
                    (f"  [{j}] {st.sql}", f"      -> {st.rows} rows (affected: {st.rows_affected})")
                )
        return "\n".join(lines)


@asynccontextmanager
async def trace_context(*rust_pools: RustPool) -> AsyncGenerator[Trace]:
    target: RustPool | list[RustPool] = rust_pools[0] if len(rust_pools) == 1 else list(rust_pools)
    recorder = RustTraceRecorder(target)
    tr = Trace(recorder)
    token = _ACTIVE_TRACES.set((*_ACTIVE_TRACES.get(), recorder))
    try:
        yield tr
    finally:
        _ACTIVE_TRACES.reset(token)
        tr._finalize()


@runtime_checkable
class TelemetryHook(Protocol):
    def on_flush(self, event: WireFlushInfo) -> None: ...
