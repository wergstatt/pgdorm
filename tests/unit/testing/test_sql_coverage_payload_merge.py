"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

import importlib
from pathlib import Path
from typing import Any, cast

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.typing import JsonValue
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _DummyWorkerNode,
    _load_plugin_module,
    _make_config,
)

pytestmark = pytest.mark.unit


def _load_sql_cov_internal() -> Any:
    rec = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    cov = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
    runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
    return type(
        "_Cov",
        (),
        {
            "_STATE": cov._STATE,
            "_SCOPED_RECORDERS": cov._SCOPED_RECORDERS,
            "CoverageSchemaSpec": rec.CoverageSchemaSpec,
            "prepare_query_probe": staticmethod(runner.prepare_query_probe),
        },
    )()


def _load_plugin() -> Any:
    return _load_plugin_module(cast(pytest.Config, None))


def _sample_branch(idx: int, *, outcome: str = "true") -> SqlBranch:
    return SqlBranch(
        branch_id=f"b{idx}",
        kind=SqlBranchKind.CASE_ARM,
        outcome=outcome,
        sql_fragment=f"peanut_points = {idx}",
        description=f"CASE arm {idx}",
    )


def _query_payload(
    *,
    shape_hash: str = "deadbeef00000001",
    branch_count: int = 2,
    hit_mask_hex: str = "0",
    hit_counts: list[int] | None = None,
    executions: int = 1,
) -> dict[str, JsonValue]:
    return {
        "shape_hash": shape_hash,
        "sql": "SELECT guest_id FROM ops.guest",
        "op_tag": None,
        "callsites": [],
        "branches": [
            {
                "branch_id": f"b{i}",
                "kind": "case_arm",
                "outcome": f"when[{i}]",
                "sql_fragment": f"peanut_points = {i}",
                "description": f"arm {i}",
            }
            for i in range(branch_count)
        ],
        "hit_mask_hex": hit_mask_hex,
        "hit_counts": [0] * branch_count if hit_counts is None else hit_counts,
        "executions": executions,
        "unprobeable_reason": None,
        "probe_errors": [],
    }


def test_from_json_and_from_payload_reject_corrupt_syntax_and_invalid_values() -> None:
    for bad_json in ("", "{truncated", "null", "123", '"hello"', "[]"):
        with pytest.raises((ValueError, TypeError)):
            SqlCoverageReport.from_json(bad_json)

    # Non-hex hit_mask_hex and unknown SqlBranchKind raise ValueError.
    with pytest.raises(ValueError, match="invalid literal"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(hit_mask_hex="zzzz")]}
        )

    bad_kind_q = _query_payload()
    bad_kind_q["branches"] = [
        {
            "branch_id": "b0",
            "kind": "not_a_real_kind",
            "outcome": "true",
            "sql_fragment": "x",
            "description": "x",
        }
    ]
    with pytest.raises(ValueError, match="not_a_real_kind"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [bad_kind_q]})


def test_from_payload_rejects_negative_hit_mask_hex() -> None:
    payload = {
        "schema_version": 1,
        "queries": [_query_payload(branch_count=10, hit_mask_hex="-1", hit_counts=[0] * 10)],
    }
    with pytest.raises(ValueError, match="hit_mask"):
        SqlCoverageReport.from_payload(payload)


def test_from_json_rejects_missing_queries_and_unsupported_schema_version() -> None:
    with pytest.raises((KeyError, ValueError)):
        SqlCoverageReport.from_json("{}")
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_json('{"schema_version": 999, "queries": []}')


def test_from_payload_rejects_negative_counts_and_hit_counts_length_mismatch() -> None:
    with pytest.raises(ValueError, match="executions"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(executions=-5)]}
        )
    with pytest.raises(ValueError, match="hit_counts"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(branch_count=2, hit_counts=[-1, 0])]}
        )
    with pytest.raises(ValueError, match="hit_counts"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [_query_payload(branch_count=4, hit_counts=[1, 0])],
            }
        )


def test_from_payload_duplicate_shape_hash_must_not_lose_coverage_on_merge() -> None:
    payload = {
        "schema_version": 1,
        "queries": [
            _query_payload(
                shape_hash="dup001", branch_count=2, hit_mask_hex="1", hit_counts=[1, 0]
            ),
            _query_payload(
                shape_hash="dup001", branch_count=2, hit_mask_hex="2", hit_counts=[0, 1]
            ),
        ],
    }
    parsed = SqlCoverageReport.from_payload(payload)
    merged = parsed.merge(SqlCoverageReport())
    assert parsed.total_branches == 2
    assert merged.covered_branches == 2


def test_merge_mismatched_branch_counts_on_same_shape_hash_raises() -> None:
    q2 = SqlQueryCoverage(
        shape_hash="mismatch00000001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(2)),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q5 = SqlQueryCoverage(
        shape_hash="mismatch00000001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(5)),
        hit_mask=0b11110,
        hit_counts=(0, 1, 1, 1, 1),
        executions=1,
    )
    with pytest.raises(ValueError, match="branch"):
        SqlCoverageReport(queries=(q2,)).merge(SqlCoverageReport(queries=(q5,)))


def test_merge_probeable_and_unprobeable_same_shape_hash_raises() -> None:
    q_ok = SqlQueryCoverage(
        shape_hash="probeconflict001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(2)),
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
    )
    q_skip = SqlQueryCoverage(
        shape_hash="probeconflict001",
        sql="SELECT guest_id FROM ops.guest",
        executions=1,
        unprobeable_reason="no_ast",
    )
    with pytest.raises(ValueError, match="unprobeable"):
        SqlCoverageReport(queries=(q_ok,)).merge(SqlCoverageReport(queries=(q_skip,)))


def test_fail_under_zero_vs_positive_on_empty_and_all_unprobeable_runs(tmp_path: Path) -> None:
    plugin = _load_plugin()
    all_unprobeable = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="unp0000000000001",
                sql="SELECT random()",
                executions=2,
                unprobeable_reason="volatile_function:random",
            ),
        )
    )
    assert all_unprobeable.total_branches == 0
    assert all_unprobeable.coverage_pct == 100.0

    prior_session = _load_sql_cov_internal()._STATE.session
    try:
        # --pgdorm-sql-cov-fail-under=0 passes on all-unprobeable run.
        cfg_zero = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=0"])
        plugin.pytest_configure(cfg_zero)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_zero,
                workeroutput={"pgdorm_sql_cov": all_unprobeable.to_payload()},
                worker_id="gw0",
            ),
            None,
        )
        sess_zero = _DummySession(cfg_zero)
        plugin.pytest_sessionfinish(sess_zero)
        assert sess_zero.exitstatus == pytest.ExitCode.OK
        plugin.pytest_unconfigure(cfg_zero)

        # --pgdorm-sql-cov-fail-under=0.1 fails on all-unprobeable run (0 coverable branches).
        cfg_pos = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=0.1"])
        plugin.pytest_configure(cfg_pos)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_pos,
                workeroutput={"pgdorm_sql_cov": all_unprobeable.to_payload()},
                worker_id="gw0",
            ),
            None,
        )
        sess_pos = _DummySession(cfg_pos)
        plugin.pytest_sessionfinish(sess_pos)
        assert sess_pos.exitstatus == pytest.ExitCode.TESTS_FAILED
        rep_pos = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(rep_pos, cfg_pos)
        assert any("0 coverable SQL branches" in ln for ln, _ in rep_pos.lines)
        plugin.pytest_unconfigure(cfg_pos)

        # Reject +/-inf on plugin CLI too.
        for bad in ("inf", "-inf"):
            bad_cfg = _make_config(plugin, [f"--pgdorm-sql-cov-fail-under={bad}"])
            with pytest.raises(pytest.UsageError):
                plugin.pytest_configure(bad_cfg)
    finally:
        if prior_session is not None:
            prior_session.install_session()

    # Same 0 vs >0 behavior in tools/sql_cov_combine.py.
    unp_file = tmp_path / "unprobeable.json"
    unp_file.write_text(all_unprobeable.to_json(), encoding="utf-8")
    assert combine_main([str(unp_file), "--fail-under", "0"]) == 0
    assert combine_main([str(unp_file), "--fail-under", "0.1"]) == 1


def test_assert_min_coverage_and_combine_reject_nan_and_out_of_range(tmp_path: Path) -> None:
    zero_cov = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="zero000000000001",
                sql="SELECT guest_id FROM ops.guest",
                branches=tuple(_sample_branch(i) for i in range(2)),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=1,
            ),
        )
    )
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        zero_cov.assert_min_coverage(float("nan"))

    p = tmp_path / "zero.json"
    p.write_text(zero_cov.to_json(), encoding="utf-8")
    for bad_threshold in (float("nan"), -5.0, 105.0):
        with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
            combine_sql_coverage([p], fail_under=bad_threshold)
