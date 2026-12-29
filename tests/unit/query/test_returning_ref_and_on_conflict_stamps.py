from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest

import pgdorm as pgd
from pgdorm.query._internal import hydration_target
from tests.test_support.dorm import (
    Booking,
    BookingChannelType,
    BookingStatusType,
    Guest,
    Region,
    Species,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_on_conflict_stamp_merge_defaults_cte_hoist_and_prepare_cache() -> None:
    # 1. Explicit updated_at in ON CONFLICT DO UPDATE must not emit a duplicate SET updated_at.
    now_ts = datetime(2026, 6, 1, tzinfo=UTC)
    b = Booking(
        dormitory_id=1,
        primary_guest_id=1,
        booking_status_type_id=BookingStatusType.PENDING,
        booking_channel_type_id=BookingChannelType.DIRECT,
        stay=pgd.types.Range(date(2026, 7, 1), date(2026, 7, 2)),
        reference_code="REF-STAMP",
    )
    oc_sql = pgd.compile(
        pgd.insert(Booking)
        .values(b)
        .on_conflict_do_update(Booking.reference_code, updated_at=now_ts)
    ).sql
    assert oc_sql.count("updated_at = ") == 1

    # 2. Merge.using_rows preserves mixed omitted default_sql columns and rejects mixed row types.
    g_default = Guest(
        email="d1@dorm.test",
        first_name="A",
        last_name="B",
        species_type_id=Species.SAVANNA,
    )
    g_explicit = Guest(
        email="d2@dorm.test",
        first_name="C",
        last_name="D",
        species_type_id=Species.SAVANNA,
        created_at=now_ts,  # ty: ignore[unknown-argument]
    )
    merge_sql = pgd.compile(
        pgd.merge(Guest)
        .using_rows([g_default, g_explicit])
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
    ).sql
    assert "CASE WHEN" in merge_sql
    with pytest.raises(TypeError, match="expected homogeneous Guest rows"):
        pgd.merge(Guest).using_rows([g_default, Region(code="XX", name="Nope")])

    # 3. Unbound CTEs inside HAVING, ON expr, semi_join ON, UPDATE/DELETE WHERE are hoisted.
    c_reg = pgd.cte("c_reg", pgd.select(Region).columns(Region.region_id))
    cte_exists = pgd.exists(pgd.select(c_reg).columns(c_reg[Region.region_id]))
    q_having = (
        pgd.select(Booking)
        .columns(Booking.dormitory_id, pgd.fn.count())
        .group_by(Booking.dormitory_id)
        .having(cte_exists)
    )
    assert pgd.compile(q_having).sql.startswith("WITH c_reg AS (")
    q_join_on = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .join(Region, on=(Booking.dormitory_id == Region.region_id) & cte_exists)
    )
    assert pgd.compile(q_join_on).sql.startswith("WITH c_reg AS (")
    q_semi = (
        pgd.select(Booking)
        .columns(Booking.booking_id)
        .semi_join(Region, on=(Booking.dormitory_id == Region.region_id) & cte_exists)
    )
    assert pgd.compile(q_semi).sql.startswith("WITH c_reg AS (")
    q_upd = pgd.update(Region).set(name="Z").where(cte_exists)
    assert pgd.compile(q_upd).sql.startswith("WITH c_reg AS (")
    q_del = pgd.delete(Region).where(cte_exists)
    assert pgd.compile(q_del).sql.startswith("WITH c_reg AS (")

    # 4. PreparedQuery._cache stays bounded across many distinct search_path values.
    pq = pgd.prepare(lambda rid: pgd.select(Region).where(Region.region_id == rid))
    for i in range(70):
        pq._template(search_path=f"tenant_{i}")
    assert len(pq._cache) <= 64
    assert pq._template(search_path="tenant_69").sql is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class _StatusTransitionRow:
    prev: str
    curr: str
    op: str


def test_returning_ref_alias_across_dml_merge_cte_and_dto() -> None:
    # UPDATE returning aliased OLD/NEW avoids output column collisions.
    upd = (
        pgd.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(
            pgd.old(Guest.first_name).alias("prev"),
            pgd.new(Guest.first_name).alias("curr"),
        )
    )
    assert pgd.compile(upd).sql.endswith("RETURNING OLD.first_name AS prev, NEW.first_name AS curr")

    # Re-aliasing replaces the previous output alias instead of nesting.
    upd_realiased = (
        pgd.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(pgd.old(Guest.first_name).alias("first").alias("prev status"))
    )
    assert pgd.compile(upd_realiased).sql.endswith('RETURNING OLD.first_name AS "prev status"')

    # DELETE returning aliased OLD.
    delete_stmt = (
        pgd.delete(Guest)
        .where(Guest.guest_id == 1)
        .returning(pgd.old(Guest.first_name).alias("removed_name"))
    )
    assert pgd.compile(delete_stmt).sql.endswith("RETURNING OLD.first_name AS removed_name")

    # MERGE returning aliased OLD/NEW/merge_action() into a DTO and a WriteCte.
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
        .returning(
            pgd.old(Guest.first_name).alias("prev"),
            pgd.new(Guest.first_name).alias("curr"),
            pgd.fn.merge_action().alias("op"),
        )
    )
    assert pgd.compile(merge_stmt).sql.endswith(
        "RETURNING OLD.first_name AS prev, NEW.first_name AS curr, merge_action() AS op"
    )
    from pgdorm.query._internal import FlatIntoTarget

    merge_t = hydration_target(merge_stmt.into(_StatusTransitionRow))
    assert isinstance(merge_t, FlatIntoTarget)
    assert merge_t.model_cls is _StatusTransitionRow

    audit_cte = pgd.cte("guest_audit", merge_stmt)
    assert dict(audit_cte._projected_cols) == {
        "prev": "text",
        "curr": "text",
        "op": "text",
    }
    cte_sql = pgd.compile(
        pgd.with_(
            audit_cte,
            query=pgd.select(audit_cte).columns(
                audit_cte[Guest.first_name.alias("prev")],
                audit_cte[Guest.first_name.alias("curr")],
                audit_cte[Guest.first_name.alias("op")],
            ),
        )
    ).sql
    assert "RETURNING OLD.first_name AS prev, NEW.first_name AS curr, merge_action() AS op" in (
        cte_sql
    )
    assert "SELECT prev, curr, op" in cte_sql

    # Reserved keyword aliases are quoted cleanly.
    reserved = (
        pgd.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(pgd.new(Guest.first_name).alias("order"))
    )
    assert pgd.compile(reserved).sql.endswith('RETURNING NEW.first_name AS "order"')

    # Empty / whitespace aliases fail eagerly with QueryBuildError.
    for bad in ("", "   "):
        with pytest.raises(pgd.errors.QueryBuildError, match="non-empty alias name"):
            pgd.old(Guest.first_name).alias(bad)
        with pytest.raises(pgd.errors.QueryBuildError, match="non-empty alias name"):
            pgd.new(Guest.first_name).alias(bad)
        with pytest.raises(pgd.errors.QueryBuildError, match="non-empty alias name"):
            pgd.fn.merge_action().alias(bad)
