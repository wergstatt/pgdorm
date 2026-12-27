import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement
from pgdorm.runtime import (
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.testing import assert_sql_cov, sql_coverage
from pgdorm.typing import JsonValue
from tests.test_support.dorm import Guest, Region
from tests.unit.runtime._sql_cov_helpers import make_branch

pytestmark = pytest.mark.unit


def test_report_payload_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="Expected JSON object"):
        SqlCoverageReport.from_json("[]")
    with pytest.raises(ValueError, match="Missing required 'schema_version'"):
        SqlCoverageReport.from_payload({})
    with pytest.raises(ValueError, match="Missing required 'schema_version'"):
        SqlCoverageReport.from_payload({"queries": []})
    with pytest.raises(TypeError, match="Expected list for 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": "bad"})
    with pytest.raises(TypeError, match="Expected object inside 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [123]})
    with pytest.raises(TypeError, match="Expected string for 'hit_mask_hex'"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [{"hit_mask_hex": 1}]})
    with pytest.raises(TypeError, match=r"Expected str \| None for 'op_tag'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "op_tag": 42,
                        "hit_mask_hex": "0",
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected int for 'executions'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "op_tag": None,
                        "hit_mask_hex": "0",
                        "executions": True,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match=r"Expected list\[int\] for 'hit_counts'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": "bad",
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected int inside 'hit_counts'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": [False],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match=r"Expected list\[str\] for 'probe_errors'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "probe_errors": 9,
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected str inside 'probe_errors'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "probe_errors": [9],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="Missing required 'queries'"):
        SqlCoverageReport.from_payload({"schema_version": 1})
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_payload({"schema_version": 99, "queries": []})
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_payload({"schema_version": True, "queries": []})
    with pytest.raises(TypeError, match="Expected int for 'decision_id'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                                "decision_id": True,
                            }
                        ],
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="decision_id must be non-negative"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                                "decision_id": -1,
                            }
                        ],
                    }
                ],
            }
        )
    with pytest.raises(TypeError, match="Expected bool for 'is_definition'"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "executions": 1,
                        "callsites": [
                            {
                                "file": "a.py",
                                "line": 1,
                                "function": "f",
                                "is_definition": "yes",
                            }
                        ],
                    }
                ],
            }
        )
    bad_shard = tmp_path / "corrupt.json"
    bad_shard.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match=r"corrupt\.json"):
        SqlCoverageReport.merge_json_files((bad_shard,))
    missing_shard = tmp_path / "does_not_exist.json"
    with pytest.raises(ValueError, match=r"does_not_exist\.json"):
        SqlCoverageReport.merge_json_files((missing_shard,))
    with pytest.raises(ValueError, match="hit_mask_hex"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {"shape_hash": "a", "sql": "SELECT 1", "hit_mask_hex": "-1", "executions": 1}
                ],
            }
        )
    with pytest.raises(ValueError, match="hit_counts length"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "hit_counts": [1],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="hit_counts entries"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "a",
                        "sql": "SELECT 1",
                        "hit_mask_hex": "0",
                        "branches": [
                            {
                                "branch_id": "b0",
                                "kind": "where_predicate",
                                "outcome": "true",
                                "sql_fragment": "x",
                                "description": "x",
                            }
                        ],
                        "hit_counts": [-1],
                        "executions": 1,
                    }
                ],
            }
        )
    with pytest.raises(ValueError, match="executions must be non-negative"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {"shape_hash": "a", "sql": "SELECT 1", "hit_mask_hex": "0", "executions": -1}
                ],
            }
        )
    q_one = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        branches=(make_branch(0),),
        hit_mask=1,
        hit_counts=(1,),
        executions=1,
    )
    q_two = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        branches=(make_branch(0), make_branch(1)),
        hit_mask=0,
        hit_counts=(0, 0),
        executions=1,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="dup",
        sql="SELECT 1",
        executions=1,
        unprobeable_reason="no_ast",
    )
    with pytest.raises(ValueError, match="incompatible branches"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_two,)))
    with pytest.raises(ValueError, match="probeable and unprobeable"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_unp,)))


def test_unprobeable_reason_and_payload_blank_validation() -> None:

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")

    # Non-str and blank/whitespace reasons raise QueryBuildError on both builders and Returning.
    upd = pgd.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1)
    for bad in ("", "   ", "\t\n", None, 42):
        with pytest.raises(pgd.QueryBuildError, match="non-empty reason"):
            pgd.select(Region).allow_unprobeable(reason=bad)  # ty: ignore[invalid-argument-type]
        with pytest.raises(pgd.QueryBuildError, match="non-empty reason"):
            upd.returning(Guest.guest_id).allow_unprobeable(
                reason=bad  # ty: ignore[invalid-argument-type]
            )

    # Blank or whitespace-only unprobeable_ack_reason / unprobeable_reason rejected in JSON payload.
    base_entry: dict[str, JsonValue] = {
        "shape_hash": "deadbeef00000001",
        "sql": "SELECT random()",
        "op_tag": None,
        "callsites": [],
        "branches": [],
        "hit_mask_hex": "0",
        "hit_counts": [],
        "executions": 1,
        "unprobeable_reason": "volatile_function:random",
        "unprobeable_ack_reason": "   ",
        "probe_errors": [],
    }
    with pytest.raises(ValueError, match="'unprobeable_ack_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [base_entry]})
    with pytest.raises(ValueError, match="'unprobeable_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [
                    {**base_entry, "unprobeable_reason": "  ", "unprobeable_ack_reason": None}
                ],
            }
        )
    # Surrounding whitespace on valid ack reason is normalized cleanly on load.
    trimmed_rep = SqlCoverageReport.from_payload(
        {
            "schema_version": 1,
            "queries": [{**base_entry, "unprobeable_ack_reason": "  valid ack  "}],
        }
    )
    assert trimmed_rep.queries[0].unprobeable_ack_reason == "valid ack"

    # prepare_query_probe(None, ...) fallback path with extra_tables remains covered.
    compiled = compile_statement(pgd.select(Region).where(Region.code == "EU"))
    with SqlCoverageRecorder() as rec:
        _, pending = sql_cov_mod.prepare_query_probe(None, compiled, extra_tables=(Region,))
        assert pending is not None
        sql_cov_mod.finish_probe(pending)
    assert len(rec.report().queries) == 1


def test_assert_sql_cov_and_report_fail_on_probe_errors_by_default(tmp_path: Path) -> None:
    err_q = SqlQueryCoverage(
        shape_hash="e1e2e3e4e5e6e7e8",
        sql="SELECT 1",
        op_tag="probe.err",
        callsites=(SqlCallsite(file="app/q.py", line=10, function="run"),),
        branches=(make_branch(0),),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
        probe_errors=("division by zero",),
    )
    report = SqlCoverageReport(queries=(err_q,))

    with pytest.raises(AssertionError, match="probe errors"):
        assert_sql_cov(report)
    assert_sql_cov(report, allow_probe_errors=True)

    with pytest.raises(AssertionError, match="probe errors"):
        report.assert_min_coverage(100.0)
    report.assert_min_coverage(100.0, allow_probe_errors=True)

    from pgdorm.testing import SqlCoverageConfig

    with sql_coverage(SqlCoverageConfig(capture_probe_sql=True, root=tmp_path)) as cov:
        assert cov._capture_probe_sql is True
        assert cov._root == str(tmp_path.resolve())
