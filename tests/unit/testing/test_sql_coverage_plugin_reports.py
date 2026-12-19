"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import importlib
import json
from pathlib import Path

import pytest

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.typing import SqlReportTargets
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _load_plugin_module,
    _make_config,
    _sample_report,
)


def test_to_probes_sql_and_report_targets(tmp_path: Path) -> None:
    q_probed = SqlQueryCoverage(
        shape_hash="aaa1111111111111",
        sql='SELECT "a"\n\nFROM "t"\nWHERE "a" > $1',
        op_tag="items.load",
        branches=(
            SqlBranch(
                branch_id="b0",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="true",
                sql_fragment='"a" > $1',
                description="predicate true",
            ),
            SqlBranch(
                branch_id="b1",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="false",
                sql_fragment='"a" > $1',
                description="predicate false",
            ),
        ),
        hit_mask=0b01,
        hit_counts=(3, 0),
        executions=3,
        probe_sql='SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";',
        probe_timing="pre",
        callsites=(SqlCallsite(file=str(tmp_path / "app.py"), line=42, function="load_items"),),
    )
    q_branchless = SqlQueryCoverage(
        shape_hash="bbb2222222222222",
        sql='SELECT 1 FROM "t"',
        branches=(
            SqlBranch(
                branch_id="r0",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="non_empty",
                sql_fragment="result",
                description="at least one row",
            ),
            SqlBranch(
                branch_id="r1",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="empty",
                sql_fragment="result",
                description="zero rows",
            ),
        ),
        hit_mask=0b11,
        hit_counts=(),
        executions=2,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="ccc3333333333333",
        sql="SELECT clock_timestamp()",
        executions=1,
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    report = SqlCoverageReport(queries=(q_probed, q_branchless, q_unp))
    rendered = report.to_probes_sql(base_dir=tmp_path)
    assert "-- pgdorm SQL Branch Coverage Probes (3/4 branches, 75.0%)" in rendered
    assert "op_tag=items.load" in rendered
    assert "-- callsite: app.py:42 (load_items)" in rendered
    assert "[HIT x3] where_predicate:true" in rendered
    assert "[MISS] where_predicate:false" in rendered
    assert "[HIT x1] where_predicate:non_empty" in rendered
    assert 'SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";' in rendered
    assert "-- (no SQL probe: result-derived or branchless)" in rendered
    assert "-- (unprobeable: volatile_function:clock_timestamp)" in rendered
    assert "\n--\n" in rendered

    default_on = SqlReportTargets.parse((), default_term_missing=True)
    assert default_on.show_term is True
    assert default_on.show_missing is True
    assert default_on.needs_probe_sql is False

    default_off = SqlReportTargets.parse((), default_term_missing=False)
    assert default_off.show_term is False
    assert default_off.show_missing is False
    default_off.write_files(report, base_dir=tmp_path)

    full = SqlReportTargets.parse(
        (
            "term-missing",
            f"json:{tmp_path / 'out' / 'cov.json'}",
            f"lcov:{tmp_path / 'out' / 'cov.lcov'}",
            f"cobertura:{tmp_path / 'out' / 'cov.xml'}",
            f"codequality:{tmp_path / 'out' / 'cq.json'}",
            f"probes:{tmp_path / 'out' / 'probes.sql'}",
        ),
        default_term_missing=False,
    )
    assert full.needs_probe_sql is True
    full.write_files(report, base_dir=tmp_path)
    assert (tmp_path / "out" / "probes.sql").is_file()

    with pytest.raises(ValueError, match="non-empty file path"):
        SqlReportTargets.parse(("probes:   ",), default_term_missing=False)
    with pytest.raises(ValueError, match="Invalid SQL coverage report spec"):
        SqlReportTargets.parse(("xml:bad.xml",), default_term_missing=False)


def test_sql_coverage_report_diff_and_formatting(tmp_path: Path) -> None:
    b0 = SqlBranch(
        branch_id="b0",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment="active = $1",
        description="active true",
    )
    b1 = SqlBranch(
        branch_id="b1",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="false",
        sql_fragment="active = $1",
        description="active false",
    )
    b2 = SqlBranch(
        branch_id="b2",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="unknown",
        sql_fragment="active = $1",
        description="active unknown",
    )
    q_base = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        callsites=(SqlCallsite(file="app/queries.py", line=10, function="list_guests"),),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_removed = SqlQueryCoverage(
        shape_hash="2222222222222222",
        sql="SELECT id FROM room WHERE floor > $1",
        branches=(b0, b1),
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
    )
    baseline = SqlCoverageReport(queries=(q_base, q_removed), root=str(tmp_path))

    # Identical report has 0 delta and no regressions.
    same = baseline.diff(baseline)
    assert same.delta_pct == 0.0
    assert same.has_regressions is False
    assert "SQL Coverage Diff: 75.0% -> 75.0% (+0.0 pp)" in same.format_term(base_dir=tmp_path)

    # Current report: b0 regresses, b1 newly covered, b2 not in baseline (ignored in delta),
    # plus new query, new unprobeable query, and new probe error query.
    q_curr = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        callsites=(),
        branches=(b0, b1, b2),
        hit_mask=0b010,
        hit_counts=(0, 3, 0),
        executions=3,
    )
    q_new = SqlQueryCoverage(
        shape_hash="3333333333333333",
        sql="SELECT code FROM dormitory WHERE country = $1",
        op_tag="desk.dorms",
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="4444444444444444",
        sql="SELECT clock_timestamp()",
        executions=1,
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    q_err = SqlQueryCoverage(
        shape_hash="5555555555555555",
        sql="SELECT 1",
        executions=1,
        probe_errors=("syntax error",),
    )
    current = SqlCoverageReport(queries=(q_curr, q_new, q_unp, q_err))
    diff = current.diff(baseline)

    assert diff.has_regressions is True
    assert len(diff.regressed) == 1
    assert diff.regressed[0].branch.branch_id == "b0"
    assert len(diff.newly_covered) == 1
    assert diff.newly_covered[0].branch.branch_id == "b1"
    assert [q.shape_hash for q in diff.new_queries] == [
        "3333333333333333",
        "4444444444444444",
        "5555555555555555",
    ]
    assert [q.shape_hash for q in diff.removed_queries] == ["2222222222222222"]
    assert [q.shape_hash for q in diff.new_unprobeable] == ["4444444444444444"]
    assert [q.shape_hash for q in diff.new_probe_errors] == ["5555555555555555"]

    rendered = diff.format_term(base_dir=tmp_path)
    assert "Regressed branches (1):" in rendered
    assert "Newly covered branches (1):" in rendered
    assert "New queries (3):" in rendered
    assert "Removed queries (1):" in rendered
    assert "New unprobeable queries (1):" in rendered
    assert "New probe errors (1):" in rendered
    assert "app/queries.py:10 (list_guests)" in rendered

    # Test op_tag and shape_hash fallback labels in delta formatting.
    q_no_cs_base = SqlQueryCoverage(
        shape_hash="6666666666666666",
        sql="SELECT 1 WHERE a = $1",
        op_tag="ops.tag",
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )
    q_no_cs_curr = SqlQueryCoverage(
        shape_hash="6666666666666666",
        sql="SELECT 1 WHERE a = $1",
        op_tag="ops.tag",
        branches=(b0,),
        hit_mask=0b0,
        hit_counts=(0,),
        executions=1,
    )
    q_shape_base = SqlQueryCoverage(
        shape_hash="7777777777777777",
        sql="SELECT 2 WHERE a = $1",
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )
    q_shape_curr = SqlQueryCoverage(
        shape_hash="7777777777777777",
        sql="SELECT 2 WHERE a = $1",
        branches=(b0,),
        hit_mask=0b0,
        hit_counts=(0,),
        executions=1,
    )
    fallback_diff = SqlCoverageReport(queries=(q_no_cs_curr, q_shape_curr)).diff(
        SqlCoverageReport(queries=(q_no_cs_base, q_shape_base))
    )
    fallback_text = fallback_diff.format_term(base_dir=tmp_path)
    assert "op:ops.tag" in fallback_text
    assert "shape:777777777777" in fallback_text
    parsed_json = json.loads(diff.to_json())
    assert parsed_json["has_regressions"] is True
    assert len(parsed_json["regressed"]) == 1


def test_plugin_baseline_and_fail_on_regression(
    pytestconfig: pytest.Config,
    tmp_path: Path,
) -> None:
    plugin = _load_plugin_module(pytestconfig)

    # --pgdorm-sql-cov-fail-on-regression without --pgdorm-sql-cov-baseline fails fast.
    cfg_missing = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-regression"])
    with pytest.raises(pytest.UsageError, match="requires --pgdorm-sql-cov-baseline"):
        plugin.pytest_configure(cfg_missing)

    # Corrupt or missing baseline file fails fast in pytest_configure.
    cfg_bad = _make_config(plugin, [f"--pgdorm-sql-cov-baseline={tmp_path / 'missing.json'}"])
    with pytest.raises(pytest.UsageError, match="Failed to load --pgdorm-sql-cov-baseline"):
        plugin.pytest_configure(cfg_bad)

    baseline_path = tmp_path / "baseline.json"
    baseline_report = _sample_report(hit_mask=0b11, hit_counts=(1, 1))
    baseline_path.write_text(baseline_report.to_json(), encoding="utf-8")

    # Regression fails session & prints diff section in terminal summary.
    cfg_reg = _make_config(
        plugin,
        [
            f"--pgdorm-sql-cov-baseline={baseline_path}",
            "--pgdorm-sql-cov-fail-on-regression",
        ],
    )
    plugin.pytest_configure(cfg_reg)
    try:
        regressed = _sample_report(hit_mask=0b01, hit_counts=(1, 0))
        q_unp = SqlQueryCoverage(
            shape_hash="9999999999999999",
            sql="SELECT clock_timestamp()",
            executions=1,
            unprobeable_reason="volatile_function:clock_timestamp",
        )
        q_err = SqlQueryCoverage(
            shape_hash="aaaaaaaaaaaaaaaa",
            sql="SELECT 1",
            executions=1,
            probe_errors=("boom",),
        )
        worker_rep = SqlCoverageReport(queries=(*regressed.queries, q_unp, q_err))

        class _Node:
            def __init__(self) -> None:
                self.config = cfg_reg
                self.gateway = type("_GW", (), {"id": "gw0"})()
                self.workeroutput = {"pgdorm_sql_cov": worker_rep.to_payload()}

        plugin.pytest_testnodedown(_Node(), None)
        session = _DummySession(cfg_reg)
        plugin.pytest_sessionfinish(session)
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED

        tr = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(tr, cfg_reg)
        assert "-:pgdorm SQL coverage diff" in tr.sections
        rendered = "\n".join(line for line, _ in tr.lines)
        assert "SQL Coverage Diff:" in rendered
        assert "regressed branch(es)" in rendered
        assert "new unprobeable query(ies)" in rendered
        assert "new probe error(s)" in rendered
        assert "coverage dropped" in rendered
    finally:
        plugin.pytest_unconfigure(cfg_reg)

    # Matching baseline passes cleanly without regressions.
    cfg_ok = _make_config(
        plugin,
        [
            f"--pgdorm-sql-cov-baseline={baseline_path}",
            "--pgdorm-sql-cov-fail-on-regression",
        ],
    )
    plugin.pytest_configure(cfg_ok)
    try:

        class _OkNode:
            def __init__(self) -> None:
                self.config = cfg_ok
                self.gateway = type("_GW", (), {"id": "gw0"})()
                self.workeroutput = {"pgdorm_sql_cov": baseline_report.to_payload()}

        plugin.pytest_testnodedown(_OkNode(), None)
        ok_session = _DummySession(cfg_ok)
        plugin.pytest_sessionfinish(ok_session)
        assert ok_session.exitstatus == pytest.ExitCode.OK
    finally:
        plugin.pytest_unconfigure(cfg_ok)

    # Exercise each individual regression cause branch in _evaluate_regression.
    eval_reg = importlib.import_module("pgdorm.testing._pytest_plugin")._evaluate_regression
    from pgdorm.typing import SqlBranchDelta, SqlCoverageDiff

    b_sample = baseline_report.queries[0].branches[0]
    delta_sample = SqlBranchDelta(
        shape_hash="0123456789abcdef",
        sql="SELECT 1",
        op_tag=None,
        callsites=(),
        branch=b_sample,
    )
    q_sample = baseline_report.queries[0]
    for single_diff in (
        SqlCoverageDiff(
            baseline_pct=50.0,
            current_pct=50.0,
            delta_pct=0.0,
            baseline_covered=1,
            baseline_total=2,
            current_covered=1,
            current_total=2,
            regressed=(delta_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=100.0,
            delta_pct=0.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=2,
            current_total=2,
            new_unprobeable=(q_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=100.0,
            delta_pct=0.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=2,
            current_total=2,
            new_probe_errors=(q_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=75.0,
            delta_pct=-25.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=3,
            current_total=4,
        ),
    ):
        assert eval_reg(single_diff, fail_on_regression=True) is not None
