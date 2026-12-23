"""Structured PostgreSQL `EXPLAIN (FORMAT JSON)` tree, policy checks, and snapshot formatting."""

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pgdorm.model import JsonValue, Table

_EPHEMERAL_SCHEMA_RE = re.compile(r'(?:"t_[0-9a-f]{12}"|t_[0-9a-f]{12})\.')

_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


def _opt_str(raw: Mapping[str, JsonValue], key: str) -> str | None:
    val = raw.get(key)
    return val if isinstance(val, str) else None


def _float_val(raw: Mapping[str, JsonValue], key: str) -> float:
    val = raw.get(key)
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0


def _opt_float(raw: Mapping[str, JsonValue], key: str) -> float | None:
    val = raw.get(key)
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None


def _opt_int(raw: Mapping[str, JsonValue], key: str) -> int | None:
    val = raw.get(key)
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float) and val.is_integer():
        return int(val)
    return None


def _str_tuple(raw: Mapping[str, JsonValue], key: str) -> tuple[str, ...]:
    val = raw.get(key)
    return tuple(str(k) for k in val) if isinstance(val, list) else ()


def _plan_children(raw: Mapping[str, JsonValue]) -> tuple[PlanNode, ...]:
    val = raw.get("Plans")
    if not isinstance(val, list):
        return ()
    return tuple(PlanNode.from_raw(c) for c in val if isinstance(c, Mapping))


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanNode:
    """One node in a PostgreSQL `EXPLAIN (FORMAT JSON)` plan tree."""

    node_type: str
    operation: str | None = None
    join_type: str | None = None
    relation_name: str | None = None
    index_name: str | None = None
    scan_direction: str | None = None
    parent_relationship: str | None = None
    startup_cost: float = 0.0
    total_cost: float = 0.0
    plan_rows: int | None = None
    plan_width: int | None = None
    actual_rows: float | None = None
    actual_loops: int | None = None
    actual_total_time_ms: float | None = None
    rows_removed_by_filter: int | None = None
    heap_fetches: int | None = None
    shared_hit_blocks: int | None = None
    shared_read_blocks: int | None = None
    temp_read_blocks: int | None = None
    temp_written_blocks: int | None = None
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
            node_type=_opt_str(raw, "Node Type") or "",
            operation=_opt_str(raw, "Operation"),
            join_type=_opt_str(raw, "Join Type"),
            relation_name=_opt_str(raw, "Relation Name"),
            index_name=_opt_str(raw, "Index Name"),
            scan_direction=_opt_str(raw, "Scan Direction"),
            parent_relationship=_opt_str(raw, "Parent Relationship"),
            startup_cost=_float_val(raw, "Startup Cost"),
            total_cost=_float_val(raw, "Total Cost"),
            plan_rows=_opt_int(raw, "Plan Rows"),
            plan_width=_opt_int(raw, "Plan Width"),
            actual_rows=_opt_float(raw, "Actual Rows"),
            actual_loops=_opt_int(raw, "Actual Loops"),
            actual_total_time_ms=_opt_float(raw, "Actual Total Time"),
            rows_removed_by_filter=_opt_int(raw, "Rows Removed by Filter"),
            heap_fetches=_opt_int(raw, "Heap Fetches"),
            shared_hit_blocks=_opt_int(raw, "Shared Hit Blocks"),
            shared_read_blocks=_opt_int(raw, "Shared Read Blocks"),
            temp_read_blocks=_opt_int(raw, "Temp Read Blocks"),
            temp_written_blocks=_opt_int(raw, "Temp Written Blocks"),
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
class ExplainPolicy:
    """Declarative planner policy enforced via `ExplainPlan.assert_policy()` or `vet_plans()`."""

    max_total_cost: float | None = None
    forbid_seq_scan: bool = True
    forbid_temp_spill: bool = True
    except_tables: tuple[type[Table], ...] = ()

    def __post_init__(self) -> None:
        if self.max_total_cost is not None and (
            isinstance(self.max_total_cost, bool)
            or not isinstance(self.max_total_cost, (int, float))
            or not math.isfinite(self.max_total_cost)
            or self.max_total_cost < 0.0
        ):
            raise ValueError(
                "ExplainPolicy.max_total_cost must be a finite non-negative number, "
                f"got {self.max_total_cost!r}"
            )
        if not isinstance(self.forbid_seq_scan, bool):
            raise TypeError("ExplainPolicy.forbid_seq_scan must be a bool")
        if not isinstance(self.forbid_temp_spill, bool):
            raise TypeError("ExplainPolicy.forbid_temp_spill must be a bool")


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


def _extract_planning_blocks(
    top: Mapping[str, JsonValue],
) -> tuple[int | None, int | None, int | None, int | None]:
    planning = top.get("Planning")
    if not isinstance(planning, Mapping):
        return None, None, None, None
    return (
        _opt_int(planning, "Shared Hit Blocks"),
        _opt_int(planning, "Shared Read Blocks"),
        _opt_int(planning, "Temp Read Blocks"),
        _opt_int(planning, "Temp Written Blocks"),
    )


class ExplainPlan:
    __slots__ = (
        "execution_time_ms",
        "planning_shared_hit_blocks",
        "planning_shared_read_blocks",
        "planning_temp_read_blocks",
        "planning_temp_written_blocks",
        "planning_time_ms",
        "raw_json",
        "root",
        "sql",
    )

    def __init__(self, sql: str, raw_json: str) -> None:
        self.sql = sql
        self.raw_json = raw_json
        parsed: JsonValue = json.loads(raw_json)
        if (
            not isinstance(parsed, list)
            or not parsed
            or not isinstance(top := parsed[0], Mapping)
            or not isinstance(plan_node := top.get("Plan"), Mapping)
        ):
            raise ValueError("Invalid EXPLAIN (FORMAT JSON) payload")
        self.root: PlanNode = PlanNode.from_raw(plan_node)
        self.planning_time_ms: float | None = _opt_float(top, "Planning Time")
        self.execution_time_ms: float | None = _opt_float(top, "Execution Time")
        (
            self.planning_shared_hit_blocks,
            self.planning_shared_read_blocks,
            self.planning_temp_read_blocks,
            self.planning_temp_written_blocks,
        ) = _extract_planning_blocks(top)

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

    @property
    def actual_rows(self) -> float | None:
        return self.root.actual_rows

    @property
    def shared_hit_blocks(self) -> int | None:
        return self.root.shared_hit_blocks

    @property
    def shared_read_blocks(self) -> int | None:
        return self.root.shared_read_blocks

    @property
    def temp_read_blocks(self) -> int | None:
        return self.root.temp_read_blocks

    @property
    def temp_written_blocks(self) -> int | None:
        return self.root.temp_written_blocks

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

    def _seq_scan_tables(self, except_tables: Iterable[type[Table]]) -> list[str]:
        allowed = {t.__pg_table__ for t in except_tables}
        return [
            n.relation_name or "<unknown>"
            for n in self._walk()
            if n.node_type == "Seq Scan" and n.relation_name not in allowed
        ]

    def _temp_spill_nodes(self, nodes: list[PlanNode]) -> list[str]:
        return [
            f"{n.node_type}(read={n.temp_read_blocks or 0}, written={n.temp_written_blocks or 0})"
            for n in nodes
            if (n.temp_read_blocks or 0) > 0 or (n.temp_written_blocks or 0) > 0
        ]

    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None:
        if bad := self._seq_scan_tables(except_tables):
            msg = f"Unexpected Seq Scan on {bad} for SQL:\n  {self.sql}\nPlan: {self.summary()}"
            raise AssertionError(msg)

    def assert_uses_index(self, index_name: str) -> None:
        if index_name not in self.index_names:
            msg = (
                f"Expected index {index_name!r} to be used, got {self.index_names!r}\n"
                f"SQL: {self.sql}\nPlan: {self.summary()}"
            )
            raise AssertionError(msg)

    def assert_index_only_scan(self, index_name: str) -> None:
        if not any(
            n.node_type == "Index Only Scan" and n.index_name == index_name for n in self._walk()
        ):
            msg = (
                f"Expected Index Only Scan using {index_name!r}, got {self.summary()}\n"
                f"SQL: {self.sql}"
            )
            raise AssertionError(msg)

    def assert_no_temp_spill(self) -> None:
        nodes = self._walk()
        if all(n.temp_read_blocks is None and n.temp_written_blocks is None for n in nodes):
            msg = (
                "assert_no_temp_spill() requires buffer counters; run "
                "explain(..., ExplainOptions(analyze=True, buffers=True))"
            )
            raise ValueError(msg)
        if spilled := self._temp_spill_nodes(nodes):
            msg = (
                f"Unexpected temp disk spill in {', '.join(spilled)} for SQL:\n"
                f"  {self.sql}\nPlan: {self.summary()}"
            )
            raise AssertionError(msg)

    def policy_violations(self, policy: ExplainPolicy) -> tuple[str, ...]:
        """Return all `ExplainPolicy` violation messages for this plan."""
        if not isinstance(policy, ExplainPolicy):
            raise TypeError(
                f"policy_violations() expects an ExplainPolicy, got {type(policy).__name__}"
            )
        reasons: list[str] = []
        if policy.forbid_seq_scan and (bad := self._seq_scan_tables(policy.except_tables)):
            reasons.append(f"Unexpected Seq Scan on {bad}")
        if policy.max_total_cost is not None and self.total_cost > policy.max_total_cost:
            reasons.append(
                f"Total cost {self.total_cost:.2f} exceeds max_total_cost="
                f"{policy.max_total_cost:.2f}"
            )
        if policy.forbid_temp_spill and (spilled := self._temp_spill_nodes(self._walk())):
            reasons.append(f"Unexpected temp disk spill in {', '.join(spilled)}")
        return tuple(reasons)

    def assert_policy(self, policy: ExplainPolicy) -> None:
        """Assert that this plan satisfies `policy`, raising `AssertionError` on violations."""
        if reasons := self.policy_violations(policy):
            details = "; ".join(reasons)
            raise AssertionError(
                f"ExplainPolicy violated ({details}) for SQL:\n  {self.sql}\nPlan: {self.summary()}"
            )

    def format_structure(self) -> str:
        """Render a deterministic, cost-free structural plan tree for snapshot testing."""
        return "\n".join(_render_plan_node(self.root, 0))
