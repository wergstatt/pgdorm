import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pgdorm._pgdorm import RustTraceRecorder
from pgdorm.table import Table

_EPHEMERAL_SCHEMA_RE = re.compile(r'(?:"t_[0-9a-f]{12}"|t_[0-9a-f]{12})\.')
_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)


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

    def format_structure(self) -> str:
        """Render a deterministic, cost-free structural plan tree for snapshot testing."""

        def _norm(text: str) -> str:
            text = _EPHEMERAL_SCHEMA_RE.sub("", text)
            return _UUID_RE.sub("<UUID>", text)

        def _render(node: dict[str, Any], depth: int) -> list[str]:
            pad = "  " * depth
            prefix = "-> " if depth > 0 else ""
            header = str(node["Node Type"])
            if "Operation" in node:
                header += f" ({node['Operation']})"
            elif "Join Type" in node:
                header += f" ({node['Join Type']})"
            if "Index Name" in node:
                header += f" using {node['Index Name']}"
            if "Relation Name" in node:
                header += f" on {node['Relation Name']}"
            scan_dir = node.get("Scan Direction")
            if scan_dir and scan_dir != "Forward":
                header += f" [{scan_dir}]"
            parent_rel = node.get("Parent Relationship")
            if parent_rel and depth > 0:
                header = f"[{parent_rel}] {header}"

            lines = [f"{pad}{prefix}{header}"]
            detail_pad = "  " * (depth + 1) + ("   " if depth > 0 else "")
            if "Sort Key" in node:
                keys = ", ".join(_norm(str(k)) for k in node["Sort Key"])
                lines.append(f"{detail_pad}sort_key: [{keys}]")
            for field, label in (
                ("Index Cond", "index_cond"),
                ("Recheck Cond", "recheck_cond"),
                ("Hash Cond", "hash_cond"),
                ("Merge Cond", "merge_cond"),
                ("Join Filter", "join_filter"),
                ("Filter", "filter"),
            ):
                if field in node:
                    lines.append(f"{detail_pad}{label}: {_norm(str(node[field]))}")

            for child in node.get("Plans", ()):
                lines.extend(_render(child, depth + 1))
            return lines

        return "\n".join(_render(self.root, 0))
