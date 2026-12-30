"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

from pathlib import Path

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import SqlBranchKind, SqlCoverageReport
from pgdorm.typing import JsonValue
from tests.test_support.sql_cov_helpers import make_branch, make_payload, make_query
from tests.unit.testing._plugin_helpers import _make_config
from tests.unit.testing._sql_cov_helpers import load_plugin, run_plugin_session

pytestmark = pytest.mark.unit


def _sample_branch(idx: int, *, outcome: str = "true") -> object:
    return make_branch(
        idx,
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


@pytest.mark.parametrize(
    "bad_json",
    ["", "{truncated", "null", "123", '"hello"', "[]", "{}"],
)
def test_from_json_rejects_corrupt_syntax_and_missing_keys(bad_json: str) -> None:
    with pytest.raises((ValueError, TypeError, KeyError)):
        SqlCoverageReport.from_json(bad_json)


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (make_payload(_query_payload(hit_mask_hex="zzzz")), "invalid literal"),
        (
            make_payload(_query_payload(branch_count=10, hit_mask_hex="-1", hit_counts=[0] * 10)),
            "hit_mask",
        ),
        ({"schema_version": 999, "queries": []}, "schema_version"),
        (make_payload(_query_payload(executions=-5)), "executions"),
        (make_payload(_query_payload(branch_count=2, hit_counts=[-1, 0])), "hit_counts"),
        (make_payload(_query_payload(branch_count=4, hit_counts=[1, 0])), "hit_counts"),
        (
            make_payload(
                {
                    **_query_payload(),
                    "branches": [
                        {
                            "branch_id": "b0",
                            "kind": "not_a_real_kind",
                            "outcome": "true",
                            "sql_fragment": "x",
                            "description": "x",
                        }
                    ],
                }
            ),
            "not_a_real_kind",
        ),
    ],
)
def test_from_payload_rejects_invalid_values(payload: dict[str, JsonValue], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        SqlCoverageReport.from_payload(payload)


def test_from_payload_duplicate_shape_hash_and_incompatible_merges() -> None:
    parsed = SqlCoverageReport.from_payload(
        make_payload(
            _query_payload(shape_hash="dup001", hit_mask_hex="1", hit_counts=[1, 0]),
            _query_payload(shape_hash="dup001", hit_mask_hex="2", hit_counts=[0, 1]),
        )
    )
    assert parsed.total_branches == 2
    assert parsed.merge(SqlCoverageReport()).covered_branches == 2

    q2 = make_query(
        "mismatch00000001",
        "SELECT guest_id FROM ops.guest",
        branches=tuple(make_branch(i, kind=SqlBranchKind.CASE_ARM) for i in range(2)),
        hit_mask=0b01,
    )
    q5 = make_query(
        "mismatch00000001",
        "SELECT guest_id FROM ops.guest",
        branches=tuple(make_branch(i, kind=SqlBranchKind.CASE_ARM) for i in range(5)),
        hit_mask=0b11110,
    )
    q_skip = make_query(
        "mismatch00000001", "SELECT guest_id FROM ops.guest", unprobeable_reason="no_ast"
    )
    with pytest.raises(ValueError, match="branch"):
        SqlCoverageReport(queries=(q2,)).merge(SqlCoverageReport(queries=(q5,)))
    with pytest.raises(ValueError, match="unprobeable"):
        SqlCoverageReport(queries=(q2,)).merge(SqlCoverageReport(queries=(q_skip,)))


def test_fail_under_zero_vs_positive_on_all_unprobeable_and_nan(tmp_path: Path) -> None:
    plugin = load_plugin()
    all_unp = SqlCoverageReport(
        queries=(
            make_query(
                "unp0000000000001",
                "SELECT random()",
                executions=2,
                unprobeable_reason="volatile_function:random",
            ),
        )
    )
    assert (all_unp.total_branches, all_unp.coverage_pct) == (0, 0.0)
    workers = [("gw0", {"pgdorm_sql_cov": all_unp.to_payload()}, None)]

    rc_no_floor, _ = run_plugin_session(plugin, ["--pgdorm-sql-cov"], workers)
    assert rc_no_floor == pytest.ExitCode.OK
    rc_zero, rep_zero = run_plugin_session(plugin, ["--pgdorm-sql-cov-fail-under=0"], workers)
    assert rc_zero == pytest.ExitCode.TESTS_FAILED
    assert any("0 coverable SQL branches" in ln for ln, _ in rep_zero.lines)
    rc_pos, rep_pos = run_plugin_session(plugin, ["--pgdorm-sql-cov-fail-under=0.1"], workers)
    assert rc_pos == pytest.ExitCode.TESTS_FAILED
    assert any("0 coverable SQL branches" in ln for ln, _ in rep_pos.lines)

    for bad in ("inf", "-inf"):
        with pytest.raises(pytest.UsageError):
            plugin.pytest_configure(_make_config(plugin, [f"--pgdorm-sql-cov-fail-under={bad}"]))

    unp_file = tmp_path / "unprobeable.json"
    unp_file.write_text(all_unp.to_json(), encoding="utf-8")
    assert combine_main([str(unp_file), "--fail-under", "0"]) == 1
    assert combine_main([str(unp_file), "--fail-under", "0.1"]) == 1

    zero_cov = SqlCoverageReport(
        queries=(
            make_query(
                "zero000000000001",
                "SELECT guest_id FROM ops.guest",
                branches=(make_branch(0), make_branch(1)),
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
