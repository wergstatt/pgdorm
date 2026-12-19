import json
import re
from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import groupby
from typing import Protocol, runtime_checkable

from pgdorm._pgdorm import (
    RustExecutedStmt,
    RustPool,
    RustPoolStats,
    RustTraceRecorder,
    RustWireFlush,
)
from pgdorm.model import JsonValue, Table

_ACTIVE_TRACES: ContextVar[tuple[RustTraceRecorder, ...]] = ContextVar(
    "_pgdorm_active_traces", default=()
)

_EPHEMERAL_SCHEMA_RE = re.compile(r'(?:"t_[0-9a-f]{12}"|t_[0-9a-f]{12})\.')

_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


def _opt_str(raw: Mapping[str, JsonValue], key: str) -> str | None:
    val = raw.get(key)
    return val if isinstance(val, str) else None


def _float_val(raw: Mapping[str, JsonValue], key: str) -> float:
    val = raw.get(key)
    return float(val) if isinstance(val, (int, float)) else 0.0


def _str_tuple(raw: Mapping[str, JsonValue], key: str) -> tuple[str, ...]:
    val = raw.get(key)
    return tuple(str(k) for k in val) if isinstance(val, list) else ()


def _plan_children(raw: Mapping[str, JsonValue]) -> tuple[PlanNode, ...]:
    val = raw.get("Plans")
    if not isinstance(val, list):
        return ()
    return tuple(PlanNode.from_raw(c) for c in val if isinstance(c, Mapping))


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
class PlanNode:
    node_type: str
    operation: str | None = None
    join_type: str | None = None
    relation_name: str | None = None
    index_name: str | None = None
    scan_direction: str | None = None
    parent_relationship: str | None = None
    total_cost: float = 0.0
    sort_key: tuple[str, ...] = ()
    index_cond: str | None = None
    recheck_cond: str | None = None
    hash_cond: str | None = None
    merge_cond: str | None = None
    join_filter: str | None = None
    filter: str | None = None
    plans: tuple[PlanNode, ...] = ()

    @classmethod
    def from_raw(cls, raw: Mapping[str, JsonValue]) -> PlanNode:
        return cls(
            node_type=str(raw["Node Type"]),
            operation=_opt_str(raw, "Operation"),
            join_type=_opt_str(raw, "Join Type"),
            relation_name=_opt_str(raw, "Relation Name"),
            index_name=_opt_str(raw, "Index Name"),
            scan_direction=_opt_str(raw, "Scan Direction"),
            parent_relationship=_opt_str(raw, "Parent Relationship"),
            total_cost=_float_val(raw, "Total Cost"),
            sort_key=_str_tuple(raw, "Sort Key"),
            index_cond=_opt_str(raw, "Index Cond"),
            recheck_cond=_opt_str(raw, "Recheck Cond"),
            hash_cond=_opt_str(raw, "Hash Cond"),
            merge_cond=_opt_str(raw, "Merge Cond"),
            join_filter=_opt_str(raw, "Join Filter"),
            filter=_opt_str(raw, "Filter"),
            plans=_plan_children(raw),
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


def _norm_plan_text(text: str) -> str:
    return _UUID_RE.sub("<UUID>", _EPHEMERAL_SCHEMA_RE.sub("", text))


def _format_plan_header(node: PlanNode, depth: int) -> str:
    parts = [node.node_type]
    if (tag := node.operation or node.join_type) is not None:
        parts.append(f"({tag})")
    if node.index_name is not None:
        parts.append(f"using {node.index_name}")
    if node.relation_name is not None:
        parts.append(f"on {node.relation_name}")
    if node.scan_direction and node.scan_direction != "Forward":
        parts.append(f"[{node.scan_direction}]")
    header = " ".join(parts)
    return (
        f"[{node.parent_relationship}] {header}"
        if node.parent_relationship and depth > 0
        else header
    )


def _render_plan_node(node: PlanNode, depth: int) -> list[str]:
    prefix = "-> " if depth > 0 else ""
    lines = [f"{'  ' * depth}{prefix}{_format_plan_header(node, depth)}"]
    detail_pad = "  " * (depth + 1) + ("   " if depth > 0 else "")
    if node.sort_key:
        keys = ", ".join(_norm_plan_text(k) for k in node.sort_key)
        lines.append(f"{detail_pad}sort_key: [{keys}]")
    for label in ("index_cond", "recheck_cond", "hash_cond", "merge_cond", "join_filter", "filter"):
        if (val := getattr(node, label)) is not None:
            lines.append(f"{detail_pad}{label}: {_norm_plan_text(val)}")
    for child in node.plans:
        lines.extend(_render_plan_node(child, depth + 1))
    return lines


class ExplainPlan:
    __slots__ = ("raw_json", "root", "sql")

    def __init__(self, sql: str, raw_json: str) -> None:
        self.sql = sql
        self.raw_json = raw_json
        parsed: JsonValue = json.loads(raw_json)
        if (
            not isinstance(parsed, list)
            or not parsed
            or not isinstance(parsed[0], Mapping)
            or not isinstance(plan_node := parsed[0].get("Plan"), Mapping)
        ):
            raise ValueError("Invalid EXPLAIN (FORMAT JSON) payload")
        self.root: PlanNode = PlanNode.from_raw(plan_node)

    def _walk(self, node: PlanNode | None = None) -> list[PlanNode]:
        cur = self.root if node is None else node
        return [cur, *(desc for child in cur.plans for desc in self._walk(child))]

    @property
    def node_types(self) -> list[str]:
        return [n.node_type for n in self._walk()]

    @property
    def index_names(self) -> list[str]:
        return [n.index_name for n in self._walk() if n.index_name is not None]

    @property
    def total_cost(self) -> float:
        return self.root.total_cost

    def summary(self) -> str:
        return " -> ".join(
            f"{n.node_type} using {n.index_name}"
            if n.index_name is not None
            else (
                f"{n.node_type} on {n.relation_name}"
                if n.relation_name is not None
                else n.node_type
            )
            for n in self._walk()
        )

    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None:
        allowed = {t.__pg_table__ for t in except_tables}
        bad = [
            n.relation_name or "<unknown>"
            for n in self._walk()
            if n.node_type == "Seq Scan" and n.relation_name not in allowed
        ]
        if bad:
            msg = f"Unexpected Seq Scan on {bad} for SQL:\n  {self.sql}\nPlan: {self.summary()}"
            raise AssertionError(msg)

    def assert_uses_index(self, index_name: str) -> None:
        if index_name not in self.index_names:
            msg = (
                f"Expected index {index_name!r} to be used, got {self.index_names!r}\n"
                f"SQL: {self.sql}\nPlan: {self.summary()}"
            )
            raise AssertionError(msg)

    def format_structure(self) -> str:
        """Render a deterministic, cost-free structural plan tree for snapshot testing."""
        return "\n".join(_render_plan_node(self.root, 0))


@dataclass(frozen=True, kw_only=True, slots=True)
class PoolStats:
    max_size: int
    connections_idle: int
    connections_in_use: int
    connections_opened: int
    connections_closed: int
    queries_executed: int
    rtts_total: int
    prepared_hits: int
    prepared_misses: int
    errors_total: int
    acquire_wait_us_total: int

    @property
    def connections_open(self) -> int:
        return self.connections_idle + self.connections_in_use

    @property
    def prepared_hit_ratio(self) -> float:
        total = self.prepared_hits + self.prepared_misses
        return 0.0 if total == 0 else self.prepared_hits / total

    @classmethod
    def from_raw(cls, raw: RustPoolStats) -> PoolStats:
        return cls(
            max_size=raw.max_size,
            connections_idle=raw.connections_idle,
            connections_in_use=raw.connections_in_use,
            connections_opened=raw.connections_opened,
            connections_closed=raw.connections_closed,
            queries_executed=raw.queries_executed,
            rtts_total=raw.rtts_total,
            prepared_hits=raw.prepared_hits,
            prepared_misses=raw.prepared_misses,
            errors_total=raw.errors_total,
            acquire_wait_us_total=raw.acquire_wait_us_total,
        )


@asynccontextmanager
async def trace_context(rust_pool: RustPool) -> AsyncGenerator[Trace]:
    recorder = RustTraceRecorder(rust_pool)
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
