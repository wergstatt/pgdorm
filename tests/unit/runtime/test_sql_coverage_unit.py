import importlib
import json
from pathlib import Path

import pytest

from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
)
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
from tests.test_support.sql_cov_helpers import make_branch, make_query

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
    for alias, orig in (
        (TypingSqlBranchKind, SqlBranchKind),
        (TypingSqlCallsite, SqlCallsite),
        (TypingSqlBranch, SqlBranch),
        (TypingSqlQueryCoverage, SqlQueryCoverage),
        (TypingSqlCoverageReport, SqlCoverageReport),
        (TypingSqlCoverageRecorder, SqlCoverageRecorder),
    ):
        assert alias is orig


def test_sql_query_coverage_metrics_and_large_bitmask() -> None:
    branches = tuple(make_branch(i) for i in range(80))
    mask = (1 << 0) | (1 << 63) | (1 << 64) | (1 << 79)
    q = make_query(
        "0123456789abcdef",
        "SELECT * FROM core.room WHERE ...",
        branches=branches,
        hit_mask=mask,
        executions=4,
    )
    assert (q.total_count, q.covered_count, len(q.covered_branches), len(q.missed_branches)) == (
        80,
        4,
        4,
        76,
    )
    assert q.coverage_pct == pytest.approx(5.0)

    empty_q = make_query("aaaaaaaaaaaaaaaa", "SELECT * FROM core.room", executions=0)
    assert (
        empty_q.total_count,
        empty_q.covered_count,
        empty_q.covered_branches,
        empty_q.missed_branches,
        empty_q.coverage_pct,
    ) == (0, 0, (), (), 0.0)
    partial_q = make_query(
        "bbbbbbbbbbbbbbbb",
        "WITH w AS (DELETE FROM core.room RETURNING room_id) SELECT * FROM w",
        branches=branches[:2],
        hit_mask=0b11,
        executions=0,
        unprobeable_reason="writable_cte: main query depends on w",
    )
    assert (
        partial_q.total_count,
        partial_q.covered_count,
        len(partial_q.covered_branches),
        partial_q.missed_branches,
        partial_q.coverage_pct,
    ) == (2, 2, 2, (), 100.0)


def test_report_merge_term_json_and_assertions(tmp_path: Path) -> None:
    b0, b1 = make_branch(0, outcome="true"), make_branch(1, outcome="false")
    cs_rel = SqlCallsite(
        file=(Path.cwd() / "tests" / "sample_app.py").resolve(), line=42, function="list_rooms"
    )
    cs_abs = SqlCallsite(file=Path("/external/app/orders.py"), line=10, function="load_orders")

    q_part1 = make_query(
        "1111111111111111",
        "SELECT * FROM core.room WHERE capacity > $1",
        op_tag="rooms.list",
        callsites=(cs_rel,),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_part2 = make_query(
        "1111111111111111",
        "SELECT * FROM core.room WHERE capacity > $1",
        callsites=(cs_abs,),
        branches=(b0, b1),
        hit_mask=0b10,
        hit_counts=(0, 3),
        executions=3,
        probe_errors=("probe timeout",),
    )
    q_branchless = make_query("2222222222222222", "SELECT * FROM core.room")
    q_unprobeable = make_query(
        "3333333333333333",
        "SELECT random()",
        op_tag="misc.rand",
        unprobeable_reason="volatile_function:random",
    )
    q_no_cs = make_query(
        "4444444444444444",
        "SELECT * FROM core.guest WHERE active",
        branches=(b0, b1),
        hit_mask=0b01,
    )
    q_ext_cs = make_query(
        "5555555555555555",
        "SELECT * FROM core.guest WHERE email IS NOT NULL",
        callsites=(cs_abs,),
        branches=(b0,),
        hit_mask=0b1,
    )

    r1 = SqlCoverageReport(queries=(q_part1, q_branchless, q_no_cs))
    r2 = SqlCoverageReport(queries=(q_part2, q_branchless, q_unprobeable, q_ext_cs))
    assert (r1.total_branches, r1.covered_branches, r1.missed_branches) == (4, 2, 2)
    assert r1.coverage_pct == pytest.approx(50.0)
    for rep, threshold, exc, match in (
        (r1, 75.0, AssertionError, r"50\.0%"),
        (r1, 101.0, ValueError, r"between 0\.0 and 100\.0"),
        (r1, float("nan"), ValueError, r"between 0\.0 and 100\.0"),
        (SqlCoverageReport(), 1.0, AssertionError, "0/0 coverable branches"),
        (SqlCoverageReport(), 0.0, AssertionError, "0/0 coverable branches"),
    ):
        with pytest.raises(exc, match=match):
            rep.assert_min_coverage(threshold)

    merged = r1.merge(r2)
    assert (merged.total_branches, merged.covered_branches, merged.missed_branches) == (5, 4, 1)
    assert merged.coverage_pct == pytest.approx(80.0)
    assert (len(merged.unprobeable_queries), len(merged.probe_error_queries)) == (1, 1)
    with pytest.raises(AssertionError, match="probe errors"):
        merged.assert_min_coverage(80.0)
    with pytest.raises(AssertionError, match="unacknowledged unprobeable"):
        merged.assert_min_coverage(80.0, allow_probe_errors=True)
    merged.assert_min_coverage(80.0, allow_unprobeable=True, allow_probe_errors=True)

    term_missing = merged.format_term(show_missing=True)
    for token in (
        "pgdorm SQL Branch Coverage",
        "MISS where_predicate:false",
        "Unprobeable queries (1):",
        "volatile_function:random",
        "Probe errors (1):",
        "probe timeout",
        "1 branchless, 1 unprobeable [1 unacknowledged], 1 probe errors",
    ):
        assert token in term_missing
    assert "MISS " not in merged.format_term(show_missing=False)

    f1, f2 = tmp_path / "cov1.json", tmp_path / "cov2.json"
    f1.write_text(r1.to_json(), encoding="utf-8")
    f2.write_text(r2.to_json(), encoding="utf-8")
    assert SqlCoverageReport.merge_json_files((f1, f2)) == merged
    assert SqlCoverageReport.from_payload(merged.to_payload()) == merged
    assert SqlCoverageReport.merge_json_files(()) == SqlCoverageReport()


def test_fail_closed_ack_merge_stale_acks_and_json_compat() -> None:
    sql_cov_mod = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    cs = SqlCallsite(file=Path("app/jobs.py"), line=12, function="claim_job")
    r_none = SqlCoverageReport(
        queries=(
            make_query(
                "skip000000000001",
                "SELECT uuidv7()",
                callsites=(cs,),
                unprobeable_reason="volatile_function:uuidv7",
            ),
        )
    )
    r_a = SqlCoverageReport(
        queries=(
            make_query(
                "skip000000000001",
                "SELECT uuidv7()",
                callsites=(cs,),
                unprobeable_reason="volatile_function:uuidv7",
                unprobeable_ack_reason="alpha reason",
            ),
        )
    )
    r_b = SqlCoverageReport(
        queries=(
            make_query(
                "skip000000000001",
                "SELECT uuidv7()",
                callsites=(cs,),
                unprobeable_reason="volatile_function:uuidv7",
                unprobeable_ack_reason="beta reason",
            ),
        )
    )

    for lhs, rhs, expected in (
        (r_none, r_none, None),
        (r_none, r_a, None),
        (r_a, r_none, None),
        (r_b, r_a, "alpha reason"),
        (r_a, r_b, "alpha reason"),
    ):
        assert lhs.merge(rhs).queries[0].unprobeable_ack_reason == expected
    assert r_a.merge(r_none).to_json() == r_none.merge(r_a).to_json()
    assert r_a.merge(r_none).to_codequality() == r_none.merge(r_a).to_codequality()
    assert r_a.merge(r_none).format_term() == r_none.merge(r_a).format_term()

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
    for ack, expected in (("beta", "beta"), ("alpha", "alpha"), (None, None)):
        entry.record(
            op_tag=None, callsites=(cs,), hits=None, probe_error=None, unprobeable_ack_reason=ack
        )
        assert entry.unprobeable_ack_reason == expected
    assert entry.freeze(root_path=Path.cwd()).unprobeable_ack_reason is None

    q_stale = make_query(
        "stale00000000001",
        "SELECT region_id FROM core.region",
        callsites=(cs,),
        unprobeable_ack_reason="old workaround",
    )
    rep = SqlCoverageReport(queries=(r_a.queries[0], q_stale))
    assert (
        len(rep.acknowledged_unprobeable_queries),
        rep.unacknowledged_unprobeable_queries,
        len(rep.stale_unprobeable_acks),
    ) == (1, (), 1)
    for token in (
        "SKIP (ack: alpha reason)",
        "STALE_ACK",
        "old workaround",
        "1 unprobeable [0 unacknowledged]",
    ):
        assert token in rep.format_term()
    for token in ("SKIP (UNACKNOWLEDGED)", "1 unprobeable [1 unacknowledged]"):
        assert token in r_none.format_term()
    summary = rep.to_payload()["summary"]
    assert isinstance(summary, dict)
    assert (
        summary["acknowledged_unprobeable_queries"],
        summary["unacknowledged_unprobeable_queries"],
    ) == (1, 0)
    assert SqlCoverageReport.from_json(rep.to_json()) == rep

    legacy_payload = json.loads(r_none.to_json())
    del legacy_payload["queries"][0]["unprobeable_ack_reason"]
    loaded_legacy = SqlCoverageReport.from_payload(legacy_payload)
    assert loaded_legacy.queries[0].unprobeable_ack_reason is None
    assert len(loaded_legacy.unacknowledged_unprobeable_queries) == 1

    st = sql_cov_mod._STATE
    prev_session = st.session
    assert prev_session is None or isinstance(prev_session, SqlCoverageRecorder)
    base_active = st.active
    sess_rec = SqlCoverageRecorder()
    try:
        sess_rec.install_session()
        assert st.session is sess_rec
        after_first = st.active
        assert after_first == base_active + (0 if prev_session is not None else 1)
        sess_rec.install_session()
        assert st.active == after_first
    finally:
        sess_rec.uninstall_session()
        if prev_session is not None:
            prev_session.install_session()
    assert st.session is prev_session
    assert st.active == base_active
