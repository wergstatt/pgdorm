import importlib
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm.testing import assert_sql_cov, sql_coverage
from pgdorm.typing import (
    SqlBranch as TypingSqlBranch,
)
from pgdorm.typing import (
    SqlBranchKind as TypingSqlBranchKind,
)
from pgdorm.typing import (
    SqlCallsite as TypingSqlCallsite,
)
from pgdorm.typing import (
    SqlCoverageRecorder as TypingSqlCoverageRecorder,
)
from pgdorm.typing import (
    SqlCoverageReport as TypingSqlCoverageReport,
)
from pgdorm.typing import (
    SqlQueryCoverage as TypingSqlQueryCoverage,
)
from tests.test_support.dorm import Guest, Region
from tests.unit.runtime._sql_cov_helpers import make_branch

pytestmark = pytest.mark.unit


def test_sql_branch_kind_and_typing_exports() -> None:
    expected = {
        "where_clause",
        "where_predicate",
        "having_clause",
        "having_predicate",
        "agg_filter_clause",
        "agg_filter_predicate",
        "case_arm",
        "case_predicate",
        "coalesce_arg",
        "nullif_outcome",
        "join_match",
        "join_predicate",
        "set_op_branch",
        "recursive_cte",
        "dml_match",
        "on_conflict_outcome",
        "merge_arm",
        "include_children",
        "seek_cursor",
        "optimistic_lock",
        "greatest_least_arg",
        "limit_offset",
        "distinct_outcome",
        "array_pred_outcome",
    }
    assert {m.value for m in SqlBranchKind} == expected
    assert len(SqlBranchKind) == 24
    assert TypingSqlBranchKind is SqlBranchKind
    assert TypingSqlCallsite is SqlCallsite
    assert TypingSqlBranch is SqlBranch
    assert TypingSqlQueryCoverage is SqlQueryCoverage
    assert TypingSqlCoverageReport is SqlCoverageReport
    assert TypingSqlCoverageRecorder is SqlCoverageRecorder


def test_sql_query_coverage_metrics_and_large_bitmask() -> None:
    branches = tuple(make_branch(i) for i in range(80))
    mask = (1 << 0) | (1 << 63) | (1 << 64) | (1 << 79)
    q = SqlQueryCoverage(
        shape_hash="0123456789abcdef",
        sql="SELECT * FROM core.room WHERE ...",
        branches=branches,
        hit_mask=mask,
        hit_counts=tuple(1 if (mask >> i) & 1 else 0 for i in range(80)),
        executions=4,
    )
    assert q.total_count == 80
    assert q.covered_count == 4
    assert len(q.covered_branches) == 4
    assert len(q.missed_branches) == 76
    assert q.coverage_pct == pytest.approx(5.0)

    branchless = SqlQueryCoverage(shape_hash="aaaaaaaaaaaaaaaa", sql="SELECT * FROM core.room")
    assert branchless.total_count == 0
    assert branchless.covered_count == 0
    assert branchless.covered_branches == ()
    assert branchless.missed_branches == ()
    assert branchless.coverage_pct == 100.0

    unprobeable = SqlQueryCoverage(
        shape_hash="bbbbbbbbbbbbbbbb",
        sql="WITH w AS (DELETE FROM core.room RETURNING room_id) SELECT * FROM w",
        branches=branches[:2],
        hit_mask=0b11,
        unprobeable_reason="writable_cte",
    )
    assert unprobeable.total_count == 0
    assert unprobeable.covered_count == 0
    assert unprobeable.covered_branches == ()
    assert unprobeable.missed_branches == ()
    assert unprobeable.coverage_pct == 100.0


def test_report_merge_term_json_and_assertions(tmp_path: Path) -> None:
    b0 = make_branch(0, outcome="true")
    b1 = make_branch(1, outcome="false")
    cs_rel = SqlCallsite(
        file=str((Path.cwd() / "tests" / "sample_app.py").resolve()),
        line=42,
        function="list_rooms",
    )
    cs_abs = SqlCallsite(file="/external/app/orders.py", line=10, function="load_orders")

    q_part1 = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT * FROM core.room WHERE capacity > $1",
        op_tag="rooms.list",
        callsites=(cs_rel,),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_part2 = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT * FROM core.room WHERE capacity > $1",
        callsites=(cs_abs,),
        branches=(b0, b1),
        hit_mask=0b10,
        hit_counts=(0, 3),
        executions=3,
        probe_errors=("probe timeout",),
    )
    q_branchless = SqlQueryCoverage(
        shape_hash="2222222222222222",
        sql="SELECT * FROM core.room",
        executions=1,
    )
    q_unprobeable = SqlQueryCoverage(
        shape_hash="3333333333333333",
        sql="SELECT random()",
        op_tag="misc.rand",
        executions=1,
        unprobeable_reason="volatile_function:random",
    )
    q_no_cs = SqlQueryCoverage(
        shape_hash="4444444444444444",
        sql="SELECT * FROM core.guest WHERE active",
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q_ext_cs = SqlQueryCoverage(
        shape_hash="5555555555555555",
        sql="SELECT * FROM core.guest WHERE email IS NOT NULL",
        callsites=(cs_abs,),
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )

    r1 = SqlCoverageReport(queries=(q_part1, q_branchless, q_no_cs))
    r2 = SqlCoverageReport(queries=(q_part2, q_branchless, q_unprobeable, q_ext_cs))

    assert r1.total_branches == 4
    assert r1.covered_branches == 2
    assert r1.missed_branches == 2
    assert r1.coverage_pct == pytest.approx(50.0)
    with pytest.raises(AssertionError, match=r"50\.0%"):
        r1.assert_min_coverage(75.0)
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        r1.assert_min_coverage(101.0)
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        r1.assert_min_coverage(float("nan"))
    with pytest.raises(AssertionError, match="0/0 coverable branches"):
        SqlCoverageReport().assert_min_coverage(1.0)
    SqlCoverageReport().assert_min_coverage(0.0)

    merged = r1.merge(r2)
    assert merged.total_branches == 5
    assert merged.covered_branches == 4
    assert merged.missed_branches == 1
    assert merged.coverage_pct == pytest.approx(80.0)
    assert len(merged.unprobeable_queries) == 1
    assert len(merged.probe_error_queries) == 1
    with pytest.raises(AssertionError, match="probe errors"):
        merged.assert_min_coverage(80.0)
    with pytest.raises(AssertionError, match="unacknowledged unprobeable"):
        merged.assert_min_coverage(80.0, allow_probe_errors=True)
    merged.assert_min_coverage(80.0, allow_unprobeable=True, allow_probe_errors=True)

    term_missing = merged.format_term(show_missing=True)
    assert "pgdorm SQL Branch Coverage" in term_missing
    assert "MISS where_predicate:false" in term_missing
    assert "Unprobeable queries (1):" in term_missing
    assert "volatile_function:random" in term_missing
    assert "Probe errors (1):" in term_missing
    assert "probe timeout" in term_missing
    assert "1 branchless, 1 unprobeable [1 unacknowledged], 1 probe errors" in term_missing

    term_compact = merged.format_term(show_missing=False)
    assert "MISS " not in term_compact

    # Payload + JSON + multi-file roundtrip
    f1 = tmp_path / "cov1.json"
    f2 = tmp_path / "cov2.json"
    f1.write_text(r1.to_json(), encoding="utf-8")
    f2.write_text(r2.to_json(), encoding="utf-8")
    roundtrip = SqlCoverageReport.merge_json_files((f1, f2))
    assert roundtrip == merged
    assert SqlCoverageReport.from_payload(merged.to_payload()) == merged
    assert SqlCoverageReport.merge_json_files(()) == SqlCoverageReport()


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


def test_fail_closed_ack_merge_stale_acks_and_json_compat() -> None:
    import json

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")
    cs = SqlCallsite(file="app/jobs.py", line=12, function="claim_job")

    # 1. Fail-closed merge algebra in SqlCoverageReport.merge
    q_none = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason=None,
    )
    q_ack_a = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="alpha reason",
    )
    q_ack_b = SqlQueryCoverage(
        shape_hash="skip000000000001",
        sql="SELECT uuidv7()",
        callsites=(cs,),
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="beta reason",
    )
    r_none = SqlCoverageReport(queries=(q_none,))
    r_a = SqlCoverageReport(queries=(q_ack_a,))
    r_b = SqlCoverageReport(queries=(q_ack_b,))

    # Fail-closed algebra: None ⊕ X = None; Some(b) ⊕ Some(a) = Some("alpha reason")
    assert r_none.merge(r_none).queries[0].unprobeable_ack_reason is None
    assert r_none.merge(r_a).queries[0].unprobeable_ack_reason is None
    assert r_a.merge(r_none).queries[0].unprobeable_ack_reason is None
    assert r_b.merge(r_a).queries[0].unprobeable_ack_reason == "alpha reason"
    assert r_a.merge(r_b).queries[0].unprobeable_ack_reason == "alpha reason"

    # Commutativity across JSON, CodeQuality, and format_term
    assert r_a.merge(r_none).to_json() == r_none.merge(r_a).to_json()
    assert r_a.merge(r_none).to_codequality() == r_none.merge(r_a).to_codequality()
    assert r_a.merge(r_none).format_term() == r_none.merge(r_a).format_term()

    # 2. Fail-closed merge in _MutableQueryEntry.record
    entry = sql_cov_mod._MutableQueryEntry(
        sql_cov_mod._EntryMeta(
            shape_hash="m000000000000001",
            sql="SELECT uuidv7()",
            op_tag=None,
            branches=(),
            unprobeable_reason="volatile_function:uuidv7",
            unprobeable_ack_reason="beta",
        )
    )
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason="beta"
    )
    assert entry.unprobeable_ack_reason == "beta"
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason="alpha"
    )
    assert entry.unprobeable_ack_reason == "alpha"
    entry.record(
        op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason=None
    )
    assert entry.unprobeable_ack_reason is None
    assert entry.freeze(root_path=Path.cwd()).unprobeable_ack_reason is None

    # 3. Report properties, format_term, non-fatal stale ack note, and JSON v1 backwards-compat
    q_stale = SqlQueryCoverage(
        shape_hash="stale00000000001",
        sql="SELECT region_id FROM core.region",
        callsites=(cs,),
        branches=(),
        executions=1,
        unprobeable_reason=None,
        unprobeable_ack_reason="old workaround",
    )
    rep = SqlCoverageReport(queries=(q_ack_a, q_stale))
    assert len(rep.acknowledged_unprobeable_queries) == 1
    assert rep.unacknowledged_unprobeable_queries == ()
    assert len(rep.stale_unprobeable_acks) == 1
    term = rep.format_term()
    assert "SKIP (ack: alpha reason)" in term
    assert "STALE_ACK" in term
    assert "old workaround" in term
    assert "1 unprobeable [0 unacknowledged]" in term

    term_unack = r_none.format_term()
    assert "SKIP (UNACKNOWLEDGED)" in term_unack
    assert "1 unprobeable [1 unacknowledged]" in term_unack

    payload = rep.to_payload()
    summary = payload["summary"]
    assert isinstance(summary, dict)
    assert summary["acknowledged_unprobeable_queries"] == 1
    assert summary["unacknowledged_unprobeable_queries"] == 0
    assert SqlCoverageReport.from_json(rep.to_json()) == rep

    # Backwards-compatible load of pre-v0.109.0 JSON lacking `unprobeable_ack_reason`
    legacy_payload = json.loads(r_none.to_json())
    del legacy_payload["queries"][0]["unprobeable_ack_reason"]
    loaded_legacy = SqlCoverageReport.from_payload(legacy_payload)
    assert loaded_legacy.queries[0].unprobeable_ack_reason is None
    assert len(loaded_legacy.unacknowledged_unprobeable_queries) == 1


def test_unprobeable_reason_and_payload_blank_validation() -> None:

    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov")

    # Non-str and blank/whitespace reasons raise QueryBuildError on both builders and Returning.
    upd = pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1)
    for bad in ("", "   ", "\t\n", None, 42):
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            pg.select(Region).allow_unprobeable(reason=bad)  # ty: ignore[invalid-argument-type]
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            upd.returning(Guest.guest_id).allow_unprobeable(
                reason=bad  # ty: ignore[invalid-argument-type]
            )

    # Blank or whitespace-only unprobeable_ack_reason / unprobeable_reason rejected in JSON payload.
    base_entry: dict[str, object] = {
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
    compiled = pg.query.compile_statement(pg.select(Region).where(Region.code == "EU"))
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

    with sql_coverage(capture_probe_sql=True, root=tmp_path) as cov:
        assert cov._capture_probe_sql is True
        assert cov._root == str(tmp_path.resolve())
