import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TypedDict, cast

from pgdorm._pgdorm import RustTraceRecorder
from pgdorm.model import Table

_EPHEMERAL_SCHEMA_RE = re.compile(r'(?:"t_[0-9a-f]{12}"|t_[0-9a-f]{12})\.')
_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


class RawExecutedStmtDict(TypedDict):
    sql: str
    op_tag: str | None
    shape_hash: int
    prepared_hit: bool
    rows: int
    rows_affected: int


class RawWireFlushDict(TypedDict):
    wave_index: int
    statements: list[RawExecutedStmtDict]
    sync_count: int
    bytes_sent: int
    bytes_recv: int
    wall_us: int
    pool_wait_us: int
    error_sqlstate: str | None
    error_message: str | None


RawPlanNodeDict = TypedDict(
    "RawPlanNodeDict",
    {
        "Node Type": str,
        "Operation": str,
        "Join Type": str,
        "Relation Name": str,
        "Index Name": str,
        "Scan Direction": str,
        "Parent Relationship": str,
        "Total Cost": float,
        "Sort Key": list[str],
        "Index Cond": str,
        "Recheck Cond": str,
        "Hash Cond": str,
        "Merge Cond": str,
        "Join Filter": str,
        "Filter": str,
        "Plans": list["RawPlanNodeDict"],
    },
    total=False,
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


def wire_flush_from_raw(ev: RawWireFlushDict) -> WireFlushInfo:
    return WireFlushInfo(
        wave_index=ev["wave_index"],
        statements=tuple(
            ExecutedStmtInfo(
                sql=s["sql"],
                op_tag=s.get("op_tag"),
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
        pool_wait_us=ev.get("pool_wait_us", 0),
        error_sqlstate=ev.get("error_sqlstate"),
        error_message=ev.get("error_message"),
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
    def from_raw(cls, raw: RawPlanNodeDict) -> PlanNode:
        return cls(
            node_type=str(raw["Node Type"]),
            operation=raw.get("Operation"),
            join_type=raw.get("Join Type"),
            relation_name=raw.get("Relation Name"),
            index_name=raw.get("Index Name"),
            scan_direction=raw.get("Scan Direction"),
            parent_relationship=raw.get("Parent Relationship"),
            total_cost=float(raw.get("Total Cost", 0.0)),
            sort_key=tuple(str(k) for k in raw.get("Sort Key", ())),
            index_cond=raw.get("Index Cond"),
            recheck_cond=raw.get("Recheck Cond"),
            hash_cond=raw.get("Hash Cond"),
            merge_cond=raw.get("Merge Cond"),
            join_filter=raw.get("Join Filter"),
            filter=raw.get("Filter"),
            plans=tuple(cls.from_raw(child) for child in raw.get("Plans", ())),
        )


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

    def n_plus_1_patterns(self, *, threshold: int = 3) -> list[tuple[int, int, str | None, str]]:
        """Detect `>= threshold` consecutive 1-statement flushes sharing the same `shape_hash`."""
        if threshold < 2:
            raise ValueError("threshold must be >= 2")
        patterns: list[tuple[int, int, str | None, str]] = []
        run_hash: int | None = None
        run_count = 0
        run_tag: str | None = None
        run_sql = ""

        def _flush_run() -> None:
            if run_hash is not None and run_count >= threshold:
                patterns.append((run_count, run_hash, run_tag, run_sql))

        for ev in self._events:
            if len(ev.statements) == 1 and ev.statements[0].shape_hash != 0:
                st = ev.statements[0]
                if st.shape_hash == run_hash:
                    run_count += 1
                else:
                    _flush_run()
                    run_hash = st.shape_hash
                    run_count = 1
                    run_tag = st.op_tag
                    run_sql = st.sql
            else:
                _flush_run()
                run_hash = None
                run_count = 0
        _flush_run()
        return patterns

    def assert_no_n_plus_1(self, *, threshold: int = 3) -> None:
        """Fail if consecutive single-statement flushes repeat the same query shape (N+1)."""
        patterns = self.n_plus_1_patterns(threshold=threshold)
        if patterns:
            details = "; ".join(
                f"{count}x {tag or sql.splitlines()[0]}" for count, _, tag, sql in patterns
            )
            raise AssertionError(
                f"Detected N+1 query pattern ({details}). "
                "Use pool.pipeline(), pool.split_load(), or col.in_any(...) (= ANY($1))."
            )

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
    __slots__ = ("raw_json", "root", "sql")

    def __init__(self, sql: str, raw_json: str) -> None:
        self.sql = sql
        self.raw_json = raw_json
        # typing-boundary: json.loads returns Any for PG EXPLAIN (FORMAT JSON) TypedDict payload
        parsed = cast(list[dict[str, RawPlanNodeDict]], json.loads(raw_json))
        self.root: PlanNode = PlanNode.from_raw(parsed[0]["Plan"])

    def _walk(self, node: PlanNode | None = None) -> list[PlanNode]:
        cur = self.root if node is None else node
        out = [cur]
        for child in cur.plans:
            out.extend(self._walk(child))
        return out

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
        parts: list[str] = []
        for n in self._walk():
            if n.index_name is not None:
                parts.append(f"{n.node_type} using {n.index_name}")
            elif n.relation_name is not None:
                parts.append(f"{n.node_type} on {n.relation_name}")
            else:
                parts.append(n.node_type)
        return " -> ".join(parts)

    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None:
        allowed = {t.__pg_table__ for t in except_tables}
        bad = [
            n.relation_name or "<unknown>"
            for n in self._walk()
            if n.node_type == "Seq Scan" and n.relation_name not in allowed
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

    def format_structure(self) -> str:
        """Render a deterministic, cost-free structural plan tree for snapshot testing."""

        def _norm(text: str) -> str:
            text = _EPHEMERAL_SCHEMA_RE.sub("", text)
            return _UUID_RE.sub("<UUID>", text)

        def _render(node: PlanNode, depth: int) -> list[str]:
            pad = "  " * depth
            prefix = "-> " if depth > 0 else ""
            header = node.node_type
            if node.operation is not None:
                header += f" ({node.operation})"
            elif node.join_type is not None:
                header += f" ({node.join_type})"
            if node.index_name is not None:
                header += f" using {node.index_name}"
            if node.relation_name is not None:
                header += f" on {node.relation_name}"
            if node.scan_direction and node.scan_direction != "Forward":
                header += f" [{node.scan_direction}]"
            if node.parent_relationship and depth > 0:
                header = f"[{node.parent_relationship}] {header}"

            lines = [f"{pad}{prefix}{header}"]
            detail_pad = "  " * (depth + 1) + ("   " if depth > 0 else "")
            if node.sort_key:
                keys = ", ".join(_norm(k) for k in node.sort_key)
                lines.append(f"{detail_pad}sort_key: [{keys}]")
            for val, label in (
                (node.index_cond, "index_cond"),
                (node.recheck_cond, "recheck_cond"),
                (node.hash_cond, "hash_cond"),
                (node.merge_cond, "merge_cond"),
                (node.join_filter, "join_filter"),
                (node.filter, "filter"),
            ):
                if val is not None:
                    lines.append(f"{detail_pad}{label}: {_norm(val)}")

            for child in node.plans:
                lines.extend(_render(child, depth + 1))
            return lines

        return "\n".join(_render(self.root, 0))
