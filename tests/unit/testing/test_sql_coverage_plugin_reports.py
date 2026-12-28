"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import importlib
import json
from pathlib import Path

import pytest

from pgdorm.testing import SqlCallsite, SqlCoverageReport
from pgdorm.typing import SqlBranchDelta, SqlCoverageDiff, SqlReportTargets
from tests.unit.runtime._sql_cov_helpers import make_branch, make_query
from tests.unit.testing._plugin_helpers import _make_config, _sample_report
from tests.unit.testing._sql_cov_helpers import load_plugin, run_plugin_session


def test_to_probes_sql_and_report_targets(tmp_path: Path) -> None:
    q_probed = make_query(
        "aaa1111111111111",
        'SELECT "a"\n\nFROM "t"\nWHERE "a" > $1',
        op_tag="items.load",
        branches=(
            make_branch(0, outcome="true", sql_fragment='"a" > $1', description="predicate true"),
            make_branch(1, outcome="false", sql_fragment='"a" > $1', description="predicate false"),
        ),
        hit_mask=0b01,
        hit_counts=(3, 0),
        executions=3,
        probe_sql='SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";',
        probe_timing="pre",
        callsites=(SqlCallsite(file=str(tmp_path / "app.py"), line=42, function="load_items"),),
    )
    q_branchless = make_query(
        "bbb2222222222222",
        'SELECT 1 FROM "t"',
        branches=(
            make_branch(
                0, outcome="non_empty", sql_fragment="result", description="at least one row"
            ),
            make_branch(1, outcome="empty", sql_fragment="result", description="zero rows"),
        ),
        hit_mask=0b11,
        hit_counts=(),
        executions=2,
    )
    q_unp = make_query(
        "ccc3333333333333",
        "SELECT clock_timestamp()",
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    report = SqlCoverageReport(queries=(q_probed, q_branchless, q_unp))
    rendered = report.to_probes_sql(base_dir=tmp_path)
    for token in (
        "-- pgdorm SQL Branch Coverage Probes (3/4 branches, 75.0%)",
        "op_tag=items.load",
        "-- callsite: app.py:42 (load_items)",
        "[HIT x3] where_predicate:true",
        "[MISS] where_predicate:false",
        "[HIT x1] where_predicate:non_empty",
        'SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";',
        "-- (no SQL probe: result-derived or branchless)",
        "-- (unprobeable: volatile_function:clock_timestamp)",
        "\n--\n",
    ):
        assert token in rendered

    default_on = SqlReportTargets.parse((), default_term_missing=True)
    assert (default_on.show_term, default_on.show_missing, default_on.needs_probe_sql) == (
        True,
        True,
        False,
    )
    default_off = SqlReportTargets.parse((), default_term_missing=False)
    assert (default_off.show_term, default_off.show_missing) == (False, False)
    default_off.write_files(report, base_dir=tmp_path)

    out = tmp_path / "out"
    full = SqlReportTargets.parse(
        (
            "term-missing",
            f"json:{out / 'cov.json'}",
            f"lcov:{out / 'cov.lcov'}",
            f"cobertura:{out / 'cov.xml'}",
            f"codequality:{out / 'cq.json'}",
            f"probes:{out / 'probes.sql'}",
        ),
        default_term_missing=False,
    )
    assert full.needs_probe_sql is True
    full.write_files(report, base_dir=tmp_path)
    assert (out / "probes.sql").is_file()

    for spec, match in (
        ("probes:   ", "non-empty file path"),
        ("xml:bad.xml", "Invalid SQL coverage report spec"),
    ):
        with pytest.raises(ValueError, match=match):
            SqlReportTargets.parse((spec,), default_term_missing=False)


def test_sql_coverage_report_diff_and_formatting(tmp_path: Path) -> None:
    b0 = make_branch(0, outcome="true", sql_fragment="active = $1", description="active true")
    b1 = make_branch(1, outcome="false", sql_fragment="active = $1", description="active false")
    b2 = make_branch(2, outcome="unknown", sql_fragment="active = $1", description="active unknown")
    q_base = make_query(
        "1" * 16,
        "SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        callsites=(SqlCallsite(file="app/queries.py", line=10, function="list_guests"),),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_removed = make_query(
        "2" * 16, "SELECT id FROM room WHERE floor > $1", branches=(b0, b1), hit_mask=0b11
    )
    baseline = SqlCoverageReport(queries=(q_base, q_removed), root=str(tmp_path))

    same = baseline.diff(baseline)
    assert (same.delta_pct, same.has_regressions) == (0.0, False)
    assert "SQL Coverage Diff: 75.0% -> 75.0% (+0.0 pp)" in same.format_term(base_dir=tmp_path)

    q_curr = make_query(
        "1" * 16,
        "SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        branches=(b0, b1, b2),
        hit_mask=0b010,
        hit_counts=(0, 3, 0),
        executions=3,
    )
    q_new = make_query(
        "3" * 16,
        "SELECT code FROM dormitory WHERE country = $1",
        op_tag="desk.dorms",
        branches=(b0, b1),
        hit_mask=0b01,
    )
    q_unp = make_query(
        "4" * 16, "SELECT clock_timestamp()", unprobeable_reason="volatile_function:clock_timestamp"
    )
    q_err = make_query("5" * 16, "SELECT 1", probe_errors=("syntax error",))
    diff = SqlCoverageReport(queries=(q_curr, q_new, q_unp, q_err)).diff(baseline)

    assert diff.has_regressions is True
    assert (
        [d.branch.branch_id for d in diff.regressed],
        [d.branch.branch_id for d in diff.newly_covered],
    ) == (["b0"], ["b1"])
    assert [q.shape_hash for q in diff.new_queries] == ["3" * 16, "4" * 16, "5" * 16]
    assert (
        [q.shape_hash for q in diff.removed_queries],
        [q.shape_hash for q in diff.new_unprobeable],
        [q.shape_hash for q in diff.new_probe_errors],
    ) == (["2" * 16], ["4" * 16], ["5" * 16])

    rendered = diff.format_term(base_dir=tmp_path)
    for token in (
        "Regressed branches (1):",
        "Newly covered branches (1):",
        "New queries (3):",
        "Removed queries (1):",
        "New unprobeable queries (1):",
        "New probe errors (1):",
        "app/queries.py:10 (list_guests)",
    ):
        assert token in rendered

    fallback_diff = SqlCoverageReport(
        queries=(
            make_query("6" * 16, "SELECT 1 WHERE a = $1", op_tag="ops.tag", branches=(b0,)),
            make_query("7" * 16, "SELECT 2 WHERE a = $1", branches=(b0,)),
        )
    ).diff(
        SqlCoverageReport(
            queries=(
                make_query(
                    "6" * 16,
                    "SELECT 1 WHERE a = $1",
                    op_tag="ops.tag",
                    branches=(b0,),
                    hit_mask=0b1,
                ),
                make_query("7" * 16, "SELECT 2 WHERE a = $1", branches=(b0,), hit_mask=0b1),
            )
        )
    )
    fallback_text = fallback_diff.format_term(base_dir=tmp_path)
    assert "op:ops.tag" in fallback_text
    assert "shape:777777777777" in fallback_text
    parsed_json = json.loads(diff.to_json())
    assert parsed_json["has_regressions"] is True
    assert len(parsed_json["regressed"]) == 1


def test_plugin_baseline_and_fail_on_regression(
    pytestconfig: pytest.Config, tmp_path: Path
) -> None:
    plugin = load_plugin(pytestconfig)
    for args, match in (
        (["--pgdorm-sql-cov-fail-on-regression"], "requires --pgdorm-sql-cov-baseline"),
        (
            [f"--pgdorm-sql-cov-baseline={tmp_path / 'missing.json'}"],
            "Failed to load --pgdorm-sql-cov-baseline",
        ),
    ):
        with pytest.raises(pytest.UsageError, match=match):
            plugin.pytest_configure(_make_config(plugin, args))

    baseline_path = tmp_path / "baseline.json"
    baseline_report = _sample_report(hit_mask=0b11, hit_counts=(1, 1))
    baseline_path.write_text(baseline_report.to_json(), encoding="utf-8")
    cli_args = [f"--pgdorm-sql-cov-baseline={baseline_path}", "--pgdorm-sql-cov-fail-on-regression"]

    regressed = _sample_report(hit_mask=0b01, hit_counts=(1, 0))
    worker_rep = SqlCoverageReport(
        queries=(
            *regressed.queries,
            make_query(
                "9" * 16,
                "SELECT clock_timestamp()",
                unprobeable_reason="volatile_function:clock_timestamp",
            ),
            make_query("a" * 16, "SELECT 1", probe_errors=("boom",)),
        )
    )
    rc_reg, tr = run_plugin_session(
        plugin, cli_args, [("gw0", {"pgdorm_sql_cov": worker_rep.to_payload()}, None)]
    )
    assert rc_reg == pytest.ExitCode.TESTS_FAILED
    assert "-:pgdorm SQL coverage diff" in tr.sections
    rendered = "\n".join(line for line, _ in tr.lines)
    for token in (
        "SQL Coverage Diff:",
        "regressed branch(es)",
        "new unprobeable query(ies)",
        "new probe error(s)",
        "coverage dropped",
    ):
        assert token in rendered

    rc_ok, _ = run_plugin_session(
        plugin, cli_args, [("gw0", {"pgdorm_sql_cov": baseline_report.to_payload()}, None)]
    )
    assert rc_ok == pytest.ExitCode.OK

    eval_reg = importlib.import_module("pgdorm.testing._pytest_plugin")._evaluate_regression
    q_sample = baseline_report.queries[0]
    delta_sample = SqlBranchDelta(
        shape_hash="0123456789abcdef",
        sql="SELECT 1",
        op_tag=None,
        callsites=(),
        branch=q_sample.branches[0],
    )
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
