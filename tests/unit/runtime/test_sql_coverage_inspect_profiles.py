import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import extract_coverage_cols, table_range_cols
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    Dormitory,
    Guest,
    Room,
)

pytestmark = pytest.mark.unit


def test_range_cols_srf_and_session_mutators_inspection() -> None:
    from datetime import date

    assert table_range_cols(Booking) == ("stay",)
    assert table_range_cols(Guest) == ()
    nn_cols, range_cols = extract_coverage_cols(pg.select(Booking))
    assert dict(range_cols)["booking"] == ("stay",)
    assert dict(range_cols)["desk.booking"] == ("stay",)
    assert "booking_id" in dict(nn_cols)["booking"]

    # Range lower()/upper() on NOT NULL Booking.stay must retain `unknown` via FFI range_cols.
    cov_range_lower = pg.inspect_coverage(
        pg.select(Booking).where(pg.func("lower", Booking.stay, returns=date) > date(2025, 1, 1))
    )
    assert cov_range_lower.is_probeable is True
    assert {
        b.outcome for b in cov_range_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false", "unknown"}

    # Text lower() on NOT NULL Guest.first_name still prunes `unknown`.
    cov_text_lower = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("lower", Guest.first_name, returns=str) == "jumbo")
    )
    assert {
        b.outcome for b in cov_text_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false"}

    # Strict PG functions that can return NULL on non-null args must retain `unknown`.
    for expr in (
        pg.func("substring", Guest.first_name, "xyz", returns=str) == "a",
        pg.func("to_char", Booking.created_at, "YYYY", returns=str) == "2025",
    ):
        tbl = Booking if expr is not None and "created_at" in str(expr) else Guest
        cov = pg.inspect_coverage(pg.select(tbl).where(expr))
        assert cov.is_probeable is True
        if "is_not_null" not in str(expr) and "IS NOT NULL" not in cov.sql:
            assert "unknown" in {
                b.outcome for b in cov.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
            }

    # Deceptive STABLE xact-id inspectors are marked unprobeable.
    for xact_fn in ("pg_current_xact_id_if_assigned", "txid_current_if_assigned"):
        cov_x = pg.inspect_coverage(pg.select(Guest).where(pg.func(xact_fn).is_not_null()))
        assert cov_x.unprobeable_reason == f"volatile_function:{xact_fn}"

    # SRFs nested inside CASE / COALESCE / WHERE are marked set_returning_expr.
    for stmt, expected_fn in (
        (
            pg.select(Guest).columns(
                pg.case(
                    (Guest.peanut_points > 0, pg.func("generate_series", 1, 2)), else_=pg.lit(0)
                )
            ),
            "generate_series",
        ),
        (
            pg.select(Guest).columns(pg.coalesce(pg.func("generate_series", 1, 2), pg.lit(0))),
            "generate_series",
        ),
        (
            pg.select(Guest).where(pg.func("jsonb_object_keys", pg.to_jsonb(Guest)) == "x"),
            "jsonb_object_keys",
        ),
    ):
        assert pg.inspect_coverage(stmt).unprobeable_reason == f"set_returning_expr:{expected_fn}"

    # Session-state-mutating built-ins are rejected at query-build time.
    for bad_fn in ("loread", "lowrite", "setseed", "lo_open", "pg_catalog.lo_unlink"):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(bad_fn, 1)

    cov_pg = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_catalog.lower", Guest.first_name, returns=str) == "a")
    )
    assert cov_pg.is_probeable is True


def test_sugar_provenance_and_sti_inspection() -> None:
    from dataclasses import dataclass

    from tests.test_support.dorm import CleaningTask, FrontDeskNote

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomRow:
        number: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithRooms:
        code: str
        room: list[_RoomRow]

    # 1. Select.include() emits INCLUDE_CHILDREN instead of raw lateral join noise.
    cov_inc = pg.inspect_coverage(pg.select(Dormitory).include(Room).into(_DormWithRooms))
    assert {b.kind for b in cov_inc.branches} == {SqlBranchKind.INCLUDE_CHILDREN}

    # 2. seek_after emits SEEK_CURSOR instead of compound tuple comparison explosion.
    cov_seek = pg.inspect_coverage(
        pg.select(Guest).order_by(Guest.guest_id.asc()).seek_after(10).limit(5)
    )
    assert {b.kind for b in cov_seek.branches} == {SqlBranchKind.SEEK_CURSOR}

    # 3. semi_join / anti_join strip internal auto-FK correlation noise.
    cov_semi = pg.inspect_coverage(pg.select(Dormitory).semi_join(Room))
    assert {b.kind for b in cov_semi.branches} == {SqlBranchKind.WHERE_PREDICATE}
    assert len(cov_semi.branches) == 2

    # 4. asof_join / knn_join emit concise join_match outcomes.
    cov_asof = pg.inspect_coverage(
        pg.select(Booking)
        .asof_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_asof.branches} == {SqlBranchKind.JOIN_MATCH}
    cov_knn = pg.inspect_coverage(
        pg.select(Booking)
        .knn_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
            k=2,
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_knn.branches} == {SqlBranchKind.JOIN_MATCH}

    # 5. STI CleaningTask inspection includes discriminator predicate branches.
    cov_sti = pg.inspect_coverage(
        pg.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.cleaning")
    )
    assert cov_sti.is_probeable is True
    assert cov_sti.total_count >= 2
    assert FrontDeskNote.__pg_optimistic_lock__ is True


def test_inspect_coverage_dynamic_safe_functions() -> None:
    stmt = pg.select(Guest).where(pg.func("similarity", Guest.first_name, "jumbo") > 0.3)
    cov_default = pg.inspect_coverage(stmt)
    assert cov_default.is_probeable is False
    assert cov_default.unprobeable_reason == "volatile_function:similarity"

    cov_safe = pg.inspect_coverage(stmt, safe_functions=("similarity",))
    assert cov_safe.is_probeable is True
    assert cov_safe.total_count == 3

    # Deceptive-stable built-ins remain hard-blocked even if listed in safe_functions.
    cov_deceptive = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_current_xact_id_if_assigned").is_not_null()),
        safe_functions=("pg_current_xact_id_if_assigned",),
    )
    assert cov_deceptive.is_probeable is False
    assert cov_deceptive.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"


def test_greatest_least_default_and_strict_profile_inspection() -> None:

    # GREATEST / LEAST are extracted by default (strict=False).
    q_gl = pg.select(Guest).columns(
        pg.greatest(Guest.peanut_points, pg.lit(10)).alias("hi"),
        pg.least(Guest.peanut_points, pg.lit(50)).alias("lo"),
    )
    cov_gl = pg.inspect_coverage(q_gl)
    assert cov_gl.is_probeable is True
    assert SqlBranchKind.GREATEST_LEAST_ARG in {b.kind for b in cov_gl.branches}

    # INNER JOIN, LIMIT, DISTINCT, and = ANY($1) expand only under strict=True.
    q_inner = pg.select(Dormitory).join(Room)
    assert pg.inspect_coverage(q_inner).total_count == 0
    assert SqlBranchKind.JOIN_MATCH in {
        b.kind for b in pg.inspect_coverage(q_inner, strict=True).branches
    }

    q_lim = pg.select(Guest).order_by(Guest.guest_id.asc()).limit(2)
    assert pg.inspect_coverage(q_lim).total_count == 0
    assert SqlBranchKind.LIMIT_OFFSET in {
        b.kind for b in pg.inspect_coverage(q_lim, strict=True).branches
    }

    q_dist = pg.select(Guest).columns(Guest.country).distinct()
    assert pg.inspect_coverage(q_dist).total_count == 0
    assert SqlBranchKind.DISTINCT_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_dist, strict=True).branches
    }

    q_any = pg.select(Guest).where(Guest.country.in_any(["KE", "PT"]))
    assert SqlBranchKind.ARRAY_PRED_OUTCOME not in {
        b.kind for b in pg.inspect_coverage(q_any).branches
    }
    assert SqlBranchKind.ARRAY_PRED_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_any, strict=True).branches
    }
