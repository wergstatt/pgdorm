"""PostgreSQL EXPLAIN (FORMAT JSON) plan tree (`PlanNode`, `ExplainPlan`) and policy checks."""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from pgdorm.model import Table, TableInfo
from pgdorm.runtime._primitives._options import ExplainPolicy


def _opt_str(data: dict[str, object], key: str) -> str | None:
    val = data.get(key)
    return val if isinstance(val, str) else None


def _opt_float(data: dict[str, object], key: str) -> float | None:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def _opt_int(data: dict[str, object], key: str) -> int | None:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return int(val)


def _opt_str_tuple(data: dict[str, object], key: str) -> tuple[str, ...]:
    val = data.get(key)
    if not isinstance(val, list):
        return ()
    return tuple(item for item in val if isinstance(item, str))


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanNode:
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


def _parse_plan_node(raw: dict[str, object]) -> PlanNode:
    raw_children = raw.get("Plans")
    children: list[PlanNode] = []
    if isinstance(raw_children, list):
        for child in raw_children:
            if isinstance(child, dict):
                children.append(_parse_plan_node(child))
    return PlanNode(
        node_type=str(raw.get("Node Type", "<unknown>")),
        operation=_opt_str(raw, "Operation"),
        join_type=_opt_str(raw, "Join Type"),
        relation_name=_opt_str(raw, "Relation Name"),
        index_name=_opt_str(raw, "Index Name"),
        scan_direction=_opt_str(raw, "Scan Direction"),
        parent_relationship=_opt_str(raw, "Parent Relationship"),
        startup_cost=_opt_float(raw, "Startup Cost") or 0.0,
        total_cost=_opt_float(raw, "Total Cost") or 0.0,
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
        sort_key=_opt_str_tuple(raw, "Sort Key"),
        index_cond=_opt_str(raw, "Index Cond"),
        recheck_cond=_opt_str(raw, "Recheck Cond"),
        hash_cond=_opt_str(raw, "Hash Cond"),
        merge_cond=_opt_str(raw, "Merge Cond"),
        join_filter=_opt_str(raw, "Join Filter"),
        filter=_opt_str(raw, "Filter"),
        plans=tuple(children),
    )


def _iter_nodes(node: PlanNode) -> list[PlanNode]:
    out = [node]
    for child in node.plans:
        out.extend(_iter_nodes(child))
    return out


def _sum_opt_int(nodes: list[PlanNode], getter: Callable[[PlanNode], int | None]) -> int | None:
    vals = [v for n in nodes if (v := getter(n)) is not None]
    if not vals:
        return None
    return sum(vals)


def _format_node_summary(node: PlanNode) -> str:
    label = node.node_type
    if node.index_name:
        label = f"{label} using {node.index_name}"
    elif node.relation_name:
        label = f"{label} on {node.relation_name}"
    return label


def _format_node_header(node: PlanNode) -> str:
    parts = [node.node_type]
    if node.operation:
        parts.append(f"({node.operation})")
    if node.join_type:
        parts.append(f"({node.join_type})")
    if node.scan_direction and node.scan_direction != "Forward":
        parts.append(f"[{node.scan_direction}]")
    if node.index_name:
        parts.append(f"using {node.index_name}")
    if node.relation_name:
        parts.append(f"on {node.relation_name}")
    return " ".join(parts)


def _append_structure_lines(node: PlanNode, depth: int, lines: list[str]) -> None:
    indent = "  " * depth
    if depth > 0:
        rel = f"[{node.parent_relationship}] " if node.parent_relationship else ""
        lines.append(f"{indent}-> {rel}{_format_node_header(node)}")
        sub = f"{indent}     "
    else:
        lines.append(_format_node_header(node))
        sub = "  "
    if node.sort_key:
        lines.append(f"{sub}sort_key: {', '.join(node.sort_key)}")
    for label, val in (
        ("index_cond", node.index_cond),
        ("recheck_cond", node.recheck_cond),
        ("hash_cond", node.hash_cond),
        ("merge_cond", node.merge_cond),
        ("join_filter", node.join_filter),
        ("filter", node.filter),
    ):
        if val:
            lines.append(f"{sub}{label}: {val}")
    for child in node.plans:
        _append_structure_lines(child, depth + 1, lines)


def _except_table_names(except_tables: Iterable[type[Table]]) -> set[str]:
    names: set[str] = set()
    for tbl in except_tables:
        if isinstance(tbl, type) and (meta := TableInfo.try_of(tbl)) is not None and meta.table:
            names.add(meta.table)
        elif isinstance(tbl, str):
            names.add(tbl)
    return names


def _extract_raw_plan(raw_json: str) -> tuple[dict[str, object], dict[str, object]]:
    parsed: object = json.loads(raw_json)
    if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], dict):
        raise ValueError("Invalid EXPLAIN JSON payload: expected non-empty JSON array")
    top: dict[str, object] = parsed[0]
    raw_plan = top.get("Plan")
    if type(raw_plan) is not dict:
        raise ValueError("Invalid EXPLAIN JSON payload: missing top-level 'Plan' object")
    return top, raw_plan  # ty: ignore[invalid-explicit-return]


class ExplainPlan:
    """Parsed PostgreSQL `EXPLAIN (FORMAT JSON)` query plan with guardrail assertions."""

    __slots__ = (
        "_all_nodes",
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
        top, raw_plan = _extract_raw_plan(raw_json)

        self.sql = sql
        self.raw_json = raw_json
        self.root = _parse_plan_node(raw_plan)
        self._all_nodes = _iter_nodes(self.root)
        self.planning_time_ms = _opt_float(top, "Planning Time")
        self.execution_time_ms = _opt_float(top, "Execution Time")
        planning = top.get("Planning")
        if isinstance(planning, dict):
            self.planning_shared_hit_blocks = _opt_int(planning, "Shared Hit Blocks")
            self.planning_shared_read_blocks = _opt_int(planning, "Shared Read Blocks")
            self.planning_temp_read_blocks = _opt_int(planning, "Temp Read Blocks")
            self.planning_temp_written_blocks = _opt_int(planning, "Temp Written Blocks")
        else:
            self.planning_shared_hit_blocks = None
            self.planning_shared_read_blocks = None
            self.planning_temp_read_blocks = None
            self.planning_temp_written_blocks = None

    @property
    def node_types(self) -> list[str]:
        return [n.node_type for n in self._all_nodes]

    @property
    def index_names(self) -> list[str]:
        return [n.index_name for n in self._all_nodes if n.index_name is not None]

    @property
    def seq_scan_tables(self) -> tuple[str, ...]:
        return tuple(
            n.relation_name or "<unknown>" for n in self._all_nodes if n.node_type == "Seq Scan"
        )

    @property
    def has_seq_scan(self) -> bool:
        return bool(self.seq_scan_tables)

    @property
    def total_cost(self) -> float:
        return self.root.total_cost

    @property
    def plan_rows(self) -> float:
        return float(self.root.plan_rows or 0)

    @property
    def actual_rows(self) -> float | None:
        return self.root.actual_rows

    @property
    def shared_hit_blocks(self) -> int | None:
        return _sum_opt_int(self._all_nodes, lambda n: n.shared_hit_blocks)

    @property
    def shared_read_blocks(self) -> int | None:
        return _sum_opt_int(self._all_nodes, lambda n: n.shared_read_blocks)

    @property
    def temp_read_blocks(self) -> int | None:
        return _sum_opt_int(self._all_nodes, lambda n: n.temp_read_blocks)

    @property
    def temp_written_blocks(self) -> int | None:
        return _sum_opt_int(self._all_nodes, lambda n: n.temp_written_blocks)

    def summary(self) -> str:
        return " -> ".join(_format_node_summary(n) for n in self._all_nodes)

    def format_structure(self) -> str:
        lines: list[str] = []
        _append_structure_lines(self.root, 0, lines)
        return "\n".join(lines)

    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None:
        exempt = _except_table_names(except_tables)
        offending = [t for t in self.seq_scan_tables if t not in exempt]
        if offending:
            raise AssertionError(f"Unexpected Seq Scan on {offending} in plan:\n{self.summary()}")

    def assert_uses_index(self, index_name: str) -> None:
        if index_name not in self.index_names:
            raise AssertionError(
                f"Expected index {index_name!r}, plan used {self.index_names!r}:\n{self.summary()}"
            )

    def assert_index_only_scan(self, index_name: str) -> None:
        ok = any(
            n.node_type == "Index Only Scan" and n.index_name == index_name for n in self._all_nodes
        )
        if not ok:
            raise AssertionError(
                f"Expected Index Only Scan using {index_name!r}, got:\n{self.summary()}"
            )

    def _temp_spill_nodes(self) -> list[str]:
        spills: list[str] = []
        for n in self._all_nodes:
            r = n.temp_read_blocks or 0
            w = n.temp_written_blocks or 0
            if r > 0 or w > 0:
                spills.append(f"{n.node_type}(read={r}, written={w})")
        return spills

    def assert_no_temp_spill(self) -> None:
        if self.temp_read_blocks is None and self.temp_written_blocks is None:
            raise ValueError(
                "assert_no_temp_spill() requires buffer counters "
                "(pass ExplainOptions(analyze=True, buffers=True))"
            )
        spills = self._temp_spill_nodes()
        if spills:
            raise AssertionError(f"Unexpected temp disk spill in plan: {', '.join(spills)}")

    def policy_violations(self, policy: ExplainPolicy) -> tuple[str, ...]:
        if not isinstance(policy, ExplainPolicy):
            raise TypeError(
                f"policy_violations() expects an ExplainPolicy, got {type(policy).__name__}"
            )
        reasons: list[str] = []
        if policy.forbid_seq_scan:
            exempt = _except_table_names(policy.except_tables)
            offending = [t for t in self.seq_scan_tables if t not in exempt]
            if offending:
                reasons.append(f"Unexpected Seq Scan on {', '.join(offending)}")
        if policy.max_total_cost is not None and self.total_cost > policy.max_total_cost:
            reasons.append(
                f"total_cost={self.total_cost:.2f} exceeds "
                f"max_total_cost={policy.max_total_cost:.2f}"
            )
        if policy.forbid_temp_spill:
            spills = self._temp_spill_nodes()
            if spills:
                reasons.append(f"Unexpected temp disk spill: {', '.join(spills)}")
        return tuple(reasons)

    def assert_policy(self, policy: ExplainPolicy) -> None:
        reasons = self.policy_violations(policy)
        if reasons:
            raise AssertionError("ExplainPolicy violated:\n  - " + "\n  - ".join(reasons))


def parse_explain_plan(
    sql: str,
    raw_json: str,
    *,
    policy: ExplainPolicy | None = None,
) -> ExplainPlan:
    plan = ExplainPlan(sql, raw_json)
    if policy is not None:
        plan.assert_policy(policy)
    return plan
