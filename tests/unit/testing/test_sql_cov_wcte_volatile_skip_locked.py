"""Unit tests for writable CTE partial coverage, volatile scoping, SKIP LOCKED, and 0/0 gates."""

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    SqlCoverageReport,
    assert_sql_cov,
    inspect_coverage,
)
from tests.test_support.dorm import Dormitory, Guest, Region, Room

pytestmark = pytest.mark.unit


def test_writable_cte_partial_coverage_independent_and_dependent_parts() -> None:
    # 1. Read CTE + first WriteCte + independent second WriteCte + dependent main query
    active_rooms = pgd.cte(
        "active_rooms",
        pgd.select(Room)
        .columns(Room.room_id, Room.dormitory_id, Room.max_guests)
        .where((Room.max_guests > 1) | (Room.floor == 1)),
    )
    w_upd_dorm = pgd.cte(
        "upd_dorm",
        pgd.update(Dormitory)
        .set(name="active")
        .where(Dormitory.code == "NORTH")
        .returning(Dormitory.dormitory_id),
    )
    w_upd_region = pgd.cte(
        "upd_region",
        pgd.update(Region)
        .set(name="north_region")
        .where(Region.code == "N")
        .returning(Region.region_id),
    )
    w_history = pgd.cte(
        "history",
        pgd.insert(Guest)
        .from_select(
            pgd.select(w_upd_dorm).columns(w_upd_dorm.col("dormitory_id", int)),
            (Guest.guest_id,),
        )
        .returning(Guest.guest_id),
    )

    stmt = pgd.with_(
        active_rooms,
        w_upd_dorm,
        w_upd_region,
        w_history,
        query=pgd.select(w_history).columns(w_history.col("guest_id", int)),
    )
    info = inspect_coverage(stmt)

    # Independent parts (active_rooms + upd_dorm + upd_region) MUST all be measured
    expected_branches = (
        len(inspect_coverage(active_rooms.query).branches)
        + len(inspect_coverage(w_upd_dorm.query).branches)
        + len(inspect_coverage(w_upd_region.query).branches)
    )
    assert len(info.branches) == expected_branches
    assert info.total_count == expected_branches
    assert info.probe_sql is not None
    assert info.probe_timing == "before_main"

    # Dependent parts MUST be reported by CTE name without zeroing measured branches
    assert info.unprobeable_reason is not None
    assert "writable_cte: history depends on upd_dorm" in info.unprobeable_reason
    assert "writable_cte: main query depends on history" in info.unprobeable_reason

    # 2. All-independent WriteWithQuery has 0 unprobeable parts
    indep_stmt = pgd.with_(
        w_upd_dorm,
        w_upd_region,
        query=pgd.select(Room).where(Room.max_guests > 2),
    )
    indep_info = inspect_coverage(indep_stmt)
    assert indep_info.unprobeable_reason is None
    assert len(indep_info.branches) == (
        len(inspect_coverage(w_upd_dorm.query).branches)
        + len(inspect_coverage(w_upd_region.query).branches)
        + len(inspect_coverage(pgd.select(Room).where(Room.max_guests > 2)).branches)
    )


def test_volatile_scoping_allows_clock_timestamp_in_set_and_projections() -> None:
    # clock_timestamp() in UPDATE SET is not evaluated by shadow probe -> probeable!
    upd = (
        pgd.update(Guest)
        .set(first_name=pgd.func("clock_timestamp").cast(str))
        .where(Guest.first_name == "Ada")
    )
    upd_info = inspect_coverage(upd)
    assert upd_info.unprobeable_reason is None
    assert upd_info.probe_sql is not None
    assert len(upd_info.branches) >= 4

    # clock_timestamp() in top-level SELECT projection is not evaluated by shadow probe -> probeable
    sel = (
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.func("clock_timestamp").alias("ts"))
        .where(Guest.first_name == "Ada")
    )
    sel_info = inspect_coverage(sel)
    assert sel_info.unprobeable_reason is None
    assert sel_info.probe_sql is not None
    assert len(sel_info.branches) >= 2

    # clock_timestamp() inside WHERE or CASE IS evaluated by shadow probe -> still unprobeable!
    bad_where = pgd.select(Guest).where(Guest.created_at < pgd.func("clock_timestamp"))
    assert inspect_coverage(bad_where).unprobeable_reason == "volatile_function:clock_timestamp"

    bad_case = pgd.select(Guest).columns(
        pgd.case((Guest.created_at < pgd.func("clock_timestamp"), 1), else_=0)
    )
    assert inspect_coverage(bad_case).unprobeable_reason == "volatile_function:clock_timestamp"


def test_skip_locked_is_measured_without_locks_and_annotated_in_report() -> None:
    # Classic job-queue claim: FOR UPDATE SKIP LOCKED + clock_timestamp() in SET
    claimed = pgd.cte(
        "claimed",
        pgd.select(Guest)
        .columns(Guest.guest_id)
        .where(Guest.first_name == "Ada")
        .order_by(Guest.guest_id)
        .limit(1)
        .for_update(skip_locked=True),
    )
    claim_upd = pgd.with_(
        claimed,
        query=pgd.update(Guest)
        .set(first_name=pgd.func("clock_timestamp").cast(str))
        .from_(claimed)
        .where(Guest.guest_id == claimed.col("guest_id", int)),
    )
    info = inspect_coverage(claim_upd)
    assert info.unprobeable_reason is None
    assert info.probe_sql is not None
    assert "FOR UPDATE" not in info.probe_sql
    assert "SKIP LOCKED" not in info.probe_sql
    assert any("skip_locked" in n for n in info.probe_notes)
    assert len(info.branches) >= 4

    # Direct SELECT ... FOR UPDATE SKIP LOCKED
    direct = (
        pgd.select(Guest)
        .where(Guest.first_name == "Ada")
        .order_by(Guest.guest_id)
        .limit(1)
        .for_update(skip_locked=True)
    )
    d_info = inspect_coverage(direct)
    assert d_info.unprobeable_reason is None
    assert d_info.probe_sql is not None
    assert "SKIP LOCKED" not in d_info.probe_sql
    assert any("skip_locked" in n for n in d_info.probe_notes)

    rep = SqlCoverageReport(queries=(d_info,))
    term = rep.format_term()
    assert "NOTE skip_locked" in term


def test_zero_branches_does_not_report_100_pct_and_fails_fail_under() -> None:
    empty = SqlCoverageReport()
    assert empty.total_branches == 0
    assert empty.coverage_pct == 0.0
    term = empty.format_term()
    assert "0/0 branches (n/a)" in term
    assert "100.0%" not in term
    assert "0/0 branches, n/a" in empty.to_probes_sql()

    with pytest.raises(AssertionError, match="0/0 coverable branches"):
        empty.assert_min_coverage(0.0)
    with pytest.raises(AssertionError, match="0 coverable branches"):
        assert_sql_cov(empty, fail_under=0.0)
