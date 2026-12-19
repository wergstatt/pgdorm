"""Unit tests for `PG19_IMAGE` and `assert_sql_cov(...)` diagnostics."""

import pytest

from pgdorm.testing import (
    PG18_IMAGE,
    PG19_IMAGE,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
    assert_sql_cov,
    postgres_container,
)

pytestmark = pytest.mark.unit


def _make_branch(branch_id: str, outcome: str, *, fragment: str = "x > $1") -> SqlBranch:
    return SqlBranch(
        branch_id=branch_id,
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome=outcome,
        sql_fragment=fragment,
        description=f"predicate {outcome}",
    )


def _make_query(
    *,
    shape_hash: str = "abcd1234ef567890",
    sql: str = "SELECT room_id\nFROM room\nWHERE floor > $1",
    op_tag: str | None = None,
    callsites: tuple[SqlCallsite, ...] = (),
    branches: tuple[SqlBranch, ...] = (),
    hit_mask: int = 0,
    unprobeable_reason: str | None = None,
    unprobeable_ack_reason: str | None = None,
) -> SqlQueryCoverage:
    hit_counts = tuple(1 if ((hit_mask >> i) & 1) else 0 for i in range(len(branches)))
    return SqlQueryCoverage(
        shape_hash=shape_hash,
        sql=sql,
        op_tag=op_tag,
        callsites=callsites,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=1,
        unprobeable_reason=unprobeable_reason,
        unprobeable_ack_reason=unprobeable_ack_reason,
    )


def test_pg19_image_constant_and_container_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert PG18_IMAGE == "postgres:18-alpine"
    assert PG19_IMAGE == "postgres:19-alpine"
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    ctr = postgres_container(image=PG19_IMAGE)
    assert ctr.image == PG19_IMAGE


def test_assert_sql_cov_validates_fail_under_bounds() -> None:
    empty = SqlCoverageReport()
    for invalid in (-0.1, 100.1, float("nan")):
        with pytest.raises(ValueError, match="fail_under must be between"):
            assert_sql_cov(empty, fail_under=invalid)


def test_assert_sql_cov_empty_and_passing_reports() -> None:
    empty = SqlCoverageReport()
    assert_sql_cov(empty, fail_under=0.0)
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(empty)

    b_true = _make_branch("b0", "true")
    b_false = _make_branch("b1", "false")
    covered_q = _make_query(branches=(b_true, b_false), hit_mask=0b11)
    assert_sql_cov(SqlCoverageReport(queries=(covered_q,)))

    # Partial coverage passes when fail_under is met.
    half_q = _make_query(branches=(b_true, b_false), hit_mask=0b01)
    assert_sql_cov(SqlCoverageReport(queries=(half_q,)), fail_under=50.0)


def test_assert_sql_cov_reports_missed_branches_with_location_sql_and_labels() -> None:
    b_true = _make_branch("b0", "true", fragment="floor > $1")
    b_false = _make_branch("b1", "false", fragment="floor > $1")
    long_sql = "SELECT " + ", ".join(f"col_{i}" for i in range(40)) + " FROM room WHERE floor > $1"

    fully_covered = _make_query(
        shape_hash="1111222233334444",
        sql="SELECT room_id FROM room WHERE floor = $1",
        branches=(b_true,),
        hit_mask=0b1,
    )
    partial_with_callsite = _make_query(
        shape_hash="aaaa1111bbbb2222",
        sql="SELECT room_id\nFROM room\nWHERE floor > $1",
        op_tag="rooms.upper",
        callsites=(SqlCallsite(file="app/rooms.py", line=42, function="upper_rooms"),),
        branches=(b_true, b_false),
        hit_mask=0b01,
    )
    partial_no_callsite_long = _make_query(
        shape_hash="cccc3333dddd4444",
        sql=long_sql,
        branches=(b_true, b_false),
        hit_mask=0b00,
    )
    partial_tag_no_callsite = _make_query(
        shape_hash="eeee5555ffff6666",
        sql="SELECT 1 FROM room WHERE floor > $1",
        op_tag="rooms.tagged",
        branches=(b_true,),
        hit_mask=0b0,
    )
    partial_callsite_no_tag = _make_query(
        shape_hash="9999888877776666",
        sql="SELECT room_id FROM room WHERE floor > $1",
        callsites=(SqlCallsite(file="app/rooms.py", line=99, function="plain_fn"),),
        branches=(b_true,),
        hit_mask=0b0,
    )

    report = SqlCoverageReport(
        queries=(
            fully_covered,
            partial_with_callsite,
            partial_no_callsite_long,
            partial_tag_no_callsite,
            partial_callsite_no_tag,
        )
    )
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report, fail_under=100.0)

    msg = str(exc_info.value)
    assert "is below fail_under=100.0%" in msg
    assert "111122223333" not in msg  # fully covered query omitted
    assert "app/rooms.py:42 (upper_rooms) [rooms.upper]" in msg
    assert "app/rooms.py:99 (plain_fn)" in msg
    assert "[rooms.tagged] (eeee5555)" in msg
    assert "cccc3333dddd" in msg
    assert "SQL: SELECT room_id FROM room WHERE floor > $1" in msg
    assert "..." in msg  # long SQL snippet truncated
    assert "MISS where_predicate:false [b1] — floor > $1 (predicate false)" in msg


def test_assert_sql_cov_unprobeable_handling_and_combined_diagnostics() -> None:
    b_true = _make_branch("b0", "true")
    b_false = _make_branch("b1", "false")
    covered_q = _make_query(shape_hash="aaaa000011112222", branches=(b_true,), hit_mask=0b1)
    unack_unprobeable = _make_query(
        shape_hash="bbbb000011112222",
        sql="SELECT custom_fn(room_id) FROM room",
        callsites=(SqlCallsite(file="app/custom.py", line=17, function="run_custom"),),
        unprobeable_reason="unknown function custom_fn",
    )
    ack_unprobeable = _make_query(
        shape_hash="cccc000011112222",
        sql="SELECT ext_fn(room_id) FROM room",
        callsites=(SqlCallsite(file="app/custom.py", line=25, function="run_ext"),),
        unprobeable_reason="extension function ext_fn",
        unprobeable_ack_reason="pg_trgm extension operator",
    )

    # Acknowledged unprobeable passes even with allow_unprobeable=False.
    assert_sql_cov(SqlCoverageReport(queries=(covered_q, ack_unprobeable)))

    # Unacknowledged unprobeable fails by default with file:line, SQL snippet, and reason.
    report_unack = SqlCoverageReport(queries=(covered_q, unack_unprobeable))
    with pytest.raises(AssertionError) as exc_info:
        assert_sql_cov(report_unack)
    msg = str(exc_info.value)
    assert "Unacknowledged unprobeable SQL queries (1):" in msg
    assert "app/custom.py:17 (run_custom) — unknown function custom_fn" in msg
    assert "SQL: SELECT custom_fn(room_id) FROM room" in msg
    assert "allow_unprobeable" in msg

    # Opt-in allow_unprobeable=True accepts unacknowledged unprobeable queries.
    assert_sql_cov(report_unack, allow_unprobeable=True)

    # Both unprobeable AND missed branches are reported together in one AssertionError.
    partial_q = _make_query(
        shape_hash="dddd000011112222",
        sql="SELECT room_id FROM room WHERE floor > $1",
        callsites=(SqlCallsite(file="app/custom.py", line=31, function="partial_fn"),),
        branches=(b_true, b_false),
        hit_mask=0b01,
    )
    combined = SqlCoverageReport(queries=(partial_q, unack_unprobeable))
    with pytest.raises(AssertionError) as combined_exc:
        assert_sql_cov(combined)
    combined_msg = str(combined_exc.value)
    assert "Unacknowledged unprobeable SQL queries (1):" in combined_msg
    assert "is below fail_under=100.0%" in combined_msg
    assert "app/custom.py:31 (partial_fn)" in combined_msg


async def test_assert_rls_coverage_requires_role_and_testdb_defaults_non_owning() -> None:
    import importlib

    import pgdorm as pg
    from pgdorm.testing import TestDB, assert_rls_coverage
    from tests.test_support.dorm import Guest, Region, SpeciesType

    _flatten_reset_items = importlib.import_module("pgdorm.testing._fixtures")._flatten_reset_items

    with pytest.raises(TypeError, match=r"role must be a pg\.Role instance"):
        await assert_rls_coverage(
            object(),  # ty: ignore[invalid-argument-type]
            Guest,
            role="raw_role",  # ty: ignore[invalid-argument-type]
        )

    reg = pg.Registry(Region, SpeciesType)
    assert _flatten_reset_items((reg, Region)) == (Region, SpeciesType)
    assert _flatten_reset_items((reg.freeze(),)) == (Region, SpeciesType)

    import inspect

    sig = inspect.signature(TestDB.__init__)
    assert sig.parameters["owns_pool"].default is False
