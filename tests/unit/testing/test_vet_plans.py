"""Unit tests for `PlanNode` metrics, `ExplainPolicy`, and `vet_plans()`."""

import json
from typing import Any, cast

import pytest

import pgdorm as pgd
from pgdorm.testing import VetReport, VetViolation, vet_plans
from pgdorm.typing import ExplainPlan
from tests.test_support.dorm import Guest, Room

pytestmark = pytest.mark.unit


def _make_plan(
    *,
    node_type: str = "Index Scan",
    relation_name: str = "guest",
    index_name: str | None = "pk__guest",
    total_cost: float = 8.17,
    temp_blocks: tuple[int, int] | None = None,
    include_planning: bool = True,
) -> ExplainPlan:
    node: dict[str, object] = {
        "Node Type": node_type,
        "Relation Name": relation_name,
        "Startup Cost": 0.25,
        "Total Cost": total_cost,
        "Plan Rows": 3,
        "Plan Width": 96,
    }
    if index_name is not None:
        node["Index Name"] = index_name
    if temp_blocks is not None:
        node["Temp Read Blocks"], node["Temp Written Blocks"] = temp_blocks
    top: dict[str, object] = {"Plan": node, "Planning Time": 0.42}
    if include_planning:
        top["Planning"] = {
            "Shared Hit Blocks": 12,
            "Shared Read Blocks": 2,
            "Temp Read Blocks": 0,
            "Temp Written Blocks": 0,
        }
    return ExplainPlan("SELECT * FROM desk.guest WHERE guest_id = $1", json.dumps([top]))


def test_plan_node_metrics_planning_buffers_and_explain_policy() -> None:
    plan = _make_plan(total_cost=12.5)
    assert plan.root.startup_cost == 0.25
    assert plan.root.total_cost == 12.5
    assert plan.root.plan_rows == 3
    assert plan.root.plan_width == 96
    assert plan.planning_shared_hit_blocks == 12
    assert plan.planning_shared_read_blocks == 2
    assert plan.planning_temp_read_blocks == 0
    assert plan.planning_temp_written_blocks == 0

    no_planning = _make_plan(include_planning=False)
    assert no_planning.planning_shared_hit_blocks is None
    assert no_planning.planning_shared_read_blocks is None
    assert no_planning.planning_temp_read_blocks is None
    assert no_planning.planning_temp_written_blocks is None

    # Clean plan passes strict ExplainPolicy.
    strict = pgd.ExplainPolicy(max_total_cost=50.0, forbid_seq_scan=True, forbid_temp_spill=True)
    plan.assert_policy(strict)
    assert plan.policy_violations(strict) == ()
    assert plan.node_types == ["Index Scan"]
    assert plan.index_names == ["pk__guest"]
    plan.assert_no_seq_scan()
    plan.assert_uses_index("pk__guest")
    with pytest.raises(AssertionError, match="Expected index 'missing_idx'"):
        plan.assert_uses_index("missing_idx")

    # Seq Scan, cost overflow, and temp spill all surface cleanly in policy_violations.
    bad_plan = _make_plan(
        node_type="Seq Scan",
        relation_name="guest",
        index_name=None,
        total_cost=999.0,
        temp_blocks=(4, 8),
    )
    reasons = bad_plan.policy_violations(strict)
    assert any("Seq Scan" in r for r in reasons)
    assert any("exceeds max_total_cost=50.00" in r for r in reasons)
    assert any("temp disk spill" in r for r in reasons)
    with pytest.raises(AssertionError, match="ExplainPolicy violated"):
        bad_plan.assert_policy(strict)
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        bad_plan.assert_no_seq_scan()

    # except_tables exempts the named table from Seq Scan rejection.
    exempt_policy = pgd.ExplainPolicy(
        max_total_cost=2000.0,
        forbid_seq_scan=True,
        forbid_temp_spill=False,
        except_tables=(Guest,),
    )
    bad_plan.assert_policy(exempt_policy)

    # Guardrails on ExplainPolicy and policy_violations.
    for bad_cost in (-1.0, float("inf"), float("nan"), True, "10"):
        with pytest.raises(ValueError, match="max_total_cost"):
            pgd.ExplainPolicy(max_total_cost=cast(Any, bad_cost))
    with pytest.raises(TypeError, match="forbid_seq_scan"):
        pgd.ExplainPolicy(forbid_seq_scan=cast(Any, "yes"))
    with pytest.raises(TypeError, match="forbid_temp_spill"):
        pgd.ExplainPolicy(forbid_temp_spill=cast(Any, 1))
    with pytest.raises(TypeError, match="expects an ExplainPolicy"):
        plan.policy_violations(cast(Any, {}))


async def test_vet_plans_honors_allow_seq_scan_and_formats_violations() -> None:
    good = _make_plan(node_type="Index Scan", total_cost=5.0)
    seq = _make_plan(node_type="Seq Scan", relation_name="room", index_name=None, total_cost=12.0)

    class _FakeExplainPool:
        def __init__(self, plans: list[ExplainPlan]) -> None:
            self._plans = list(plans)
            self.seen_options: list[pgd.ExplainOptions] = []

        async def explain(
            self, stmt: object, options: pgd.ExplainOptions | None = None
        ) -> ExplainPlan:
            self.seen_options.append(options or pgd.ExplainOptions())
            return self._plans.pop(0)

        _exec_explain = explain

    q_indexed = pgd.select(Guest).where(Guest.guest_id == 1).tag("guest.by_id")
    q_allowed_seq = pgd.select(Room).allow_seq_scan(reason="small lookup table").tag("room.all")
    q_bad_seq = pgd.select(Room).tag("room.unindexed")
    q_untagged = pgd.select(Room)

    pool_ok = _FakeExplainPool([good, seq])
    rep_ok = await vet_plans(cast(Any, pool_ok), [q_indexed, q_allowed_seq])
    assert isinstance(rep_ok, VetReport)
    assert rep_ok.ok is True
    assert rep_ok.checked == 2
    assert rep_ok.skipped_allow_seq_scan == 1
    assert rep_ok.violations == ()
    rep_ok.assert_ok()
    assert all(opt.generic_plan and opt.buffers for opt in pool_ok.seen_options)

    # Violations include op_tag when present and clean formatting when untagged.
    pool_bad = _FakeExplainPool([seq, seq])
    custom_opts = pgd.ExplainOptions(generic_plan=True, buffers=False)
    rep_bad = await vet_plans(
        cast(Any, pool_bad),
        [q_bad_seq, q_untagged],
        policy=pgd.ExplainPolicy(max_total_cost=10.0),
        options=custom_opts,
    )
    assert rep_bad.ok is False
    assert len(rep_bad.violations) == 2
    assert isinstance(rep_bad.violations[0], VetViolation)
    assert rep_bad.violations[0].op_tag == "room.unindexed"
    assert rep_bad.violations[1].op_tag is None
    with pytest.raises(AssertionError, match=r"(?s)#0 \[room\.unindexed\].*#1:"):
        rep_bad.assert_ok()

    with pytest.raises(TypeError, match="expects an ExplainPolicy"):
        await vet_plans(cast(Any, pool_ok), [], policy=cast(Any, "bad"))
