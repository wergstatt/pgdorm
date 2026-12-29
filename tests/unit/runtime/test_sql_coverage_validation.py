import importlib
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement
from pgdorm.runtime import SqlCallsite, SqlCoverageRecorder, SqlCoverageReport
from pgdorm.testing import SqlCoverageConfig, assert_sql_cov, sql_coverage
from pgdorm.typing import JsonValue
from tests.test_support.dorm import Guest, Region
from tests.test_support.sql_cov_helpers import (
    make_branch,
    make_branch_payload,
    make_payload,
    make_query,
    make_query_payload,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("payload", "exc", "match"),
    [
        ({}, ValueError, "Missing required 'schema_version'"),
        ({"queries": []}, ValueError, "Missing required 'schema_version'"),
        ({"schema_version": 1}, ValueError, "Missing required 'queries'"),
        ({"schema_version": 99, "queries": []}, ValueError, "schema_version"),
        ({"schema_version": True, "queries": []}, ValueError, "schema_version"),
        ({"schema_version": 1, "queries": "bad"}, TypeError, "Expected list for 'queries'"),
        ({"schema_version": 1, "queries": [123]}, TypeError, "Expected object inside 'queries'"),
        (make_payload({"hit_mask_hex": 1}), TypeError, "Expected string for 'hit_mask_hex'"),
        (
            make_payload(make_query_payload(op_tag=42)),
            TypeError,
            r"Expected str \| None for 'op_tag'",
        ),
        (
            make_payload(make_query_payload(executions=True)),
            TypeError,
            "Expected int for 'executions'",
        ),
        (
            make_payload(make_query_payload(hit_counts="bad")),
            TypeError,
            r"Expected list\[int\] for 'hit_counts'",
        ),
        (
            make_payload(make_query_payload(hit_counts=[False])),
            TypeError,
            "Expected int inside 'hit_counts'",
        ),
        (
            make_payload(make_query_payload(probe_errors=9)),
            TypeError,
            r"Expected list\[str\] for 'probe_errors'",
        ),
        (
            make_payload(make_query_payload(probe_errors=[9])),
            TypeError,
            "Expected str inside 'probe_errors'",
        ),
        (
            make_payload(make_query_payload(branches=[make_branch_payload(decision_id=True)])),
            TypeError,
            "Expected int for 'decision_id'",
        ),
        (
            make_payload(make_query_payload(branches=[make_branch_payload(decision_id=-1)])),
            ValueError,
            "decision_id must be non-negative",
        ),
        (
            make_payload(
                make_query_payload(
                    callsites=[{"file": "a.py", "line": 1, "function": "f", "is_definition": "yes"}]
                )
            ),
            TypeError,
            "Expected bool for 'is_definition'",
        ),
        (make_payload(make_query_payload(hit_mask_hex="-1")), ValueError, "hit_mask_hex"),
        (make_payload(make_query_payload(hit_counts=[1])), ValueError, "hit_counts length"),
        (
            make_payload(make_query_payload(branches=[make_branch_payload()], hit_counts=[-1])),
            ValueError,
            "hit_counts entries",
        ),
        (
            make_payload(make_query_payload(executions=-1)),
            ValueError,
            "executions must be non-negative",
        ),
    ],
)
def test_report_payload_validation_errors(
    payload: dict[str, JsonValue], exc: type[Exception], match: str
) -> None:
    with pytest.raises(exc, match=match):
        SqlCoverageReport.from_payload(payload)


def test_report_json_shard_and_merge_errors(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="Expected JSON object"):
        SqlCoverageReport.from_json("[]")
    bad_shard = tmp_path / "corrupt.json"
    bad_shard.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match=r"corrupt\.json"):
        SqlCoverageReport.merge_json_files((bad_shard,))
    with pytest.raises(ValueError, match=r"does_not_exist\.json"):
        SqlCoverageReport.merge_json_files((tmp_path / "does_not_exist.json",))

    q_one = make_query("dup", branches=(make_branch(0),), hit_mask=1)
    q_two = make_query("dup", branches=(make_branch(0), make_branch(1)))
    q_unp = make_query("dup", unprobeable_reason="no_ast")
    with pytest.raises(ValueError, match="incompatible branches"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_two,)))
    with pytest.raises(ValueError, match="probeable and unprobeable"):
        SqlCoverageReport(queries=(q_one,)).merge(SqlCoverageReport(queries=(q_unp,)))


@pytest.mark.parametrize("bad", ["", "   ", "\t\n", None, 42])
def test_unprobeable_reason_rejects_blank_or_non_str(bad: object) -> None:
    upd = pgd.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1)
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.select(Region).allow_unprobeable(reason=bad)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        upd.returning(Guest.guest_id).allow_unprobeable(reason=bad)  # ty: ignore[invalid-argument-type]


def test_unprobeable_payload_blank_validation_and_fallback() -> None:
    base_entry = make_query_payload(
        shape_hash="deadbeef00000001",
        sql="SELECT random()",
        op_tag=None,
        callsites=[],
        branches=[],
        hit_counts=[],
        unprobeable_reason="volatile_function:random",
        unprobeable_ack_reason="   ",
        probe_errors=[],
    )
    with pytest.raises(ValueError, match="'unprobeable_ack_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload(make_payload(base_entry))
    with pytest.raises(ValueError, match="'unprobeable_reason' must be a non-empty string"):
        SqlCoverageReport.from_payload(
            make_payload({**base_entry, "unprobeable_reason": "  ", "unprobeable_ack_reason": None})
        )
    trimmed = SqlCoverageReport.from_payload(
        make_payload({**base_entry, "unprobeable_ack_reason": "  valid ack  "})
    )
    assert trimmed.queries[0].unprobeable_ack_reason == "valid ack"

    probe_mod = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
    compiled = compile_statement(pgd.select(Region).where(Region.code == "EU"))
    with SqlCoverageRecorder() as rec:
        _, pending = probe_mod.prepare_query_probe(None, compiled, extra_tables=(Region,))
        assert pending is not None
        probe_mod.finish_probe(pending)
    assert len(rec.report().queries) == 1


def test_assert_sql_cov_and_report_fail_on_probe_errors_by_default(tmp_path: Path) -> None:
    err_q = make_query(
        "e1e2e3e4e5e6e7e8",
        op_tag="probe.err",
        callsites=(SqlCallsite(file=Path("app/q.py"), line=10, function="run"),),
        branches=(make_branch(0),),
        hit_mask=0b1,
        probe_errors=("division by zero",),
    )
    report = SqlCoverageReport(queries=(err_q,))
    with pytest.raises(AssertionError, match="probe errors"):
        assert_sql_cov(report)
    assert_sql_cov(report, allow_probe_errors=True)
    with pytest.raises(AssertionError, match="probe errors"):
        report.assert_min_coverage(100.0)
    report.assert_min_coverage(100.0, allow_probe_errors=True)

    with sql_coverage(SqlCoverageConfig(capture_probe_sql=True, root=tmp_path)) as cov:
        assert cov._capture_probe_sql is True
        assert cov._root == str(tmp_path.resolve())
