from dataclasses import dataclass
from datetime import date

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.query._internal import extract_coverage_cols, table_range_cols
from pgdorm.testing import inspect_coverage
from tests.test_support.dorm import (
    Booking,
    CleaningTask,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    Room,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomRow:
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormWithRooms:
    code: str
    room: list[_RoomRow]


def test_range_cols_srf_and_session_mutators_inspection() -> None:
    assert (table_range_cols(Booking), table_range_cols(Guest)) == (("stay",), ())
    nn_cols, range_cols = extract_coverage_cols(pgd.select(Booking))
    assert (dict(range_cols)["booking"], dict(range_cols)["desk.booking"]) == (("stay",), ("stay",))
    assert "booking_id" in dict(nn_cols)["booking"]

    def _where_outcomes(stmt: object) -> set[str]:
        return {
            b.outcome
            for b in inspect_coverage(stmt).branches  # ty: ignore[invalid-argument-type]
            if b.kind is SqlBranchKind.WHERE_PREDICATE
        }

    range_q = pgd.select(Booking).where(
        pgd.func("lower", Booking.stay, returns=date) > date(2025, 1, 1)
    )
    assert inspect_coverage(range_q).is_probeable is True
    assert _where_outcomes(range_q) == {"true", "false", "unknown"}

    text_q = pgd.select(Guest).where(pgd.func("lower", Guest.first_name, returns=str) == "jumbo")
    assert _where_outcomes(text_q) == {"true", "false"}

    for stmt in (
        pgd.select(Guest).where(pgd.func("substring", Guest.first_name, "xyz", returns=str) == "a"),
        pgd.select(Booking).where(
            pgd.func("to_char", Booking.created_at, "YYYY", returns=str) == "2025"
        ),
    ):
        cov = inspect_coverage(stmt)
        assert cov.is_probeable is True
        if "IS NOT NULL" not in cov.sql:
            assert "unknown" in _where_outcomes(stmt)

    for xact_fn in ("pg_current_xact_id_if_assigned", "txid_current_if_assigned"):
        cov_x = inspect_coverage(pgd.select(Guest).where(pgd.func(xact_fn).is_not_null()))
        assert cov_x.unprobeable_reason == f"volatile_function:{xact_fn}"

    srf = pgd.func("generate_series", 1, 2)
    for stmt, expected_fn in (
        (
            pgd.select(Guest).columns(pgd.case((Guest.peanut_points > 0, srf), else_=pgd.lit(0))),
            "generate_series",
        ),
        (pgd.select(Guest).columns(pgd.fn.coalesce(srf, pgd.lit(0))), "generate_series"),
        (
            pgd.select(Guest).where(
                pgd.func("regexp_split_to_table", Guest.first_name, " ") == "x"
            ),
            "regexp_split_to_table",
        ),
    ):
        assert inspect_coverage(stmt).unprobeable_reason == f"set_returning_expr:{expected_fn}"

    for bad_fn in ("loread", "lowrite", "setseed", "lo_open", "pg_catalog.lo_unlink"):
        with pytest.raises(pgd.errors.QueryBuildError, match="mutates session state"):
            pgd.func(bad_fn, 1)

    pg_fn = pgd.func("pg_catalog.lower", Guest.first_name, returns=str)
    assert inspect_coverage(pgd.select(Guest).where(pg_fn == "a")).is_probeable is True


def test_sugar_provenance_and_sti_inspection() -> None:
    inc_cov = inspect_coverage(
        pgd.select(Dormitory).include(pgd.include(Room)).into(_DormWithRooms)
    )
    assert {b.kind for b in inc_cov.branches} == {SqlBranchKind.INCLUDE_CHILDREN}

    seek_q = pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_after(10).limit(5)
    assert {b.kind for b in inspect_coverage(seek_q).branches} == {SqlBranchKind.SEEK_CURSOR}

    semi_cov = inspect_coverage(pgd.select(Dormitory).semi_join(Room))
    assert {b.kind for b in semi_cov.branches} == {SqlBranchKind.WHERE_PREDICATE}
    assert len(semi_cov.branches) == 2

    for join_q in (
        pgd.select(Booking)
        .asof_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        )
        .allow_seq_scan(reason="unit inspection"),
        pgd.select(Booking)
        .knn_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
            k=2,
        )
        .allow_seq_scan(reason="unit inspection"),
    ):
        assert {b.kind for b in inspect_coverage(join_q).branches} == {SqlBranchKind.JOIN_MATCH}

    cov_sti = inspect_coverage(
        pgd.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.cleaning")
    )
    assert cov_sti.is_probeable
    assert cov_sti.total_count >= 2
    assert FrontDeskNote.__pg_optimistic_lock__ is True


def test_inspect_coverage_dynamic_safe_functions() -> None:
    stmt = pgd.select(Guest).where(pgd.func("similarity", Guest.first_name, "jumbo") > 0.3)
    assert (
        inspect_coverage(stmt).is_probeable,
        inspect_coverage(stmt).unprobeable_reason,
    ) == (False, "volatile_function:similarity")
    cov_safe = inspect_coverage(stmt, safe_functions=("similarity",))
    assert (cov_safe.is_probeable, cov_safe.total_count) == (True, 3)

    cov_deceptive = inspect_coverage(
        pgd.select(Guest).where(pgd.func("pg_current_xact_id_if_assigned").is_not_null()),
        safe_functions=("pg_current_xact_id_if_assigned",),
    )
    assert (cov_deceptive.is_probeable, cov_deceptive.unprobeable_reason) == (
        False,
        "volatile_function:pg_current_xact_id_if_assigned",
    )


def test_greatest_least_default_and_strict_profile_inspection() -> None:
    q_gl = pgd.select(Guest).columns(
        pgd.fn.greatest(Guest.peanut_points, pgd.lit(10)).alias("hi"),
        pgd.fn.least(Guest.peanut_points, pgd.lit(50)).alias("lo"),
    )
    cov_gl = inspect_coverage(q_gl)
    assert cov_gl.is_probeable
    assert SqlBranchKind.GREATEST_LEAST_ARG in {b.kind for b in cov_gl.branches}

    for stmt, expected_kind in (
        (pgd.select(Dormitory).join(Room), SqlBranchKind.JOIN_MATCH),
        (pgd.select(Guest).order_by(Guest.guest_id.asc()).limit(2), SqlBranchKind.LIMIT_OFFSET),
        (pgd.select(Guest).columns(Guest.country).distinct(), SqlBranchKind.DISTINCT_OUTCOME),
        (
            pgd.select(Guest).where(Guest.country.in_any(["KE", "PT"])),
            SqlBranchKind.ARRAY_PRED_OUTCOME,
        ),
    ):
        assert expected_kind not in {b.kind for b in inspect_coverage(stmt).branches}
        assert expected_kind in {b.kind for b in inspect_coverage(stmt, strict=True).branches}
