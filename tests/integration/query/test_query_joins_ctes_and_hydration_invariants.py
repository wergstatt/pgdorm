"""Live PostgreSQL integration tests for joins, CTEs, expressions, MERGE, and hydration."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    BookingStatus,
    CardPayment,
    CleaningTask,
    Dormitory,
    Guest,
    Payment,
    PaymentMethod,
    Room,
)
from tests.test_support.factories import DormSeededEnv, seed_full_dorm


@dataclass(frozen=True, kw_only=True, slots=True)
class _NestedRoomRow:
    room_id: int
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingWithRequiredRoomRow:
    booking_id: int
    room: _NestedRoomRow


@pytest.mark.xfail(
    strict=True,
    reason=(
        "JOIN ... ON (... OR ...) omits parentheses before AND <sti_filter> and CROSS JOIN drops "
        "the STI extra_filter, leaking BankTransfer and VoucherPayment rows through CardPayment"
    ),
)
async def test_join_on_or_predicate_and_cross_join_enforce_sti_variant_scope(
    dorm_seeded: DormSeededEnv,
) -> None:
    or_rows = await dorm_seeded.pool.all(
        pg.select(Booking)
        .left_join(
            CardPayment,
            on=(CardPayment.booking_id == Booking.booking_id) | (CardPayment.amount == Decimal(-1)),
        )
        .columns(Booking.booking_id, CardPayment.payment_id, CardPayment.payment_method_type_id)
    )
    leaked_or = [r for r in or_rows if r[2] is not None and r[2] != PaymentMethod.CARD]

    cross_rows = await dorm_seeded.pool.all(
        pg.select(Booking)
        .join(CardPayment, kind=pg.enums.JoinKind.CROSS)
        .columns(Booking.booking_id, CardPayment.payment_method_type_id)
    )
    leaked_cross = [r for r in cross_rows if r[1] != PaymentMethod.CARD]

    assert leaked_or == []
    assert leaked_cross == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Aliased expressions compare against bare column alias instead of underlying expression, "
        "silently evaluating WHERE max_weight_kg > 5000 (5 rows) instead of * 2 > 5000 (7 rows)"
    ),
)
async def test_aliased_expression_comparison_evaluates_expression_not_table_column(
    dorm_seeded: DormSeededEnv,
) -> None:
    expected_count = sum(1 for r in dorm_seeded.seed.rooms if r.max_weight_kg * 2 > 5000)
    doubled = (Room.max_weight_kg * 2).alias("max_weight_kg")

    rows = await dorm_seeded.pool.all(
        pg.select(Room).columns(Room.room_id, doubled).where(doubled > 5000)
    )
    compiled_ref = pg.compile(
        pg.select(Room).join(Dormitory).where(pg.col_ref("dormitory_id", table="room") == 1)
    )
    assert len(rows) == expected_count
    assert "room.dormitory_id = $1" in compiled_ref.sql


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Merge.when_matched_update rewrites Target.col RHS to source alias s.col (overwriting "
        "target floor 1 with source floor 51) and maps self-merge target expressions to s"
    ),
)
async def test_merge_target_column_rhs_and_self_merge_preserve_target_alias(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    r0 = seed.rooms[0]
    orig_floor = r0.floor

    source_sub = (
        pg.select(Room)
        .columns(Room.room_id, (Room.floor + 50).alias("floor"))
        .where(Room.room_id == r0.room_id)
    )
    (_, updated_floor) = await dorm_db.one(
        pg.merge(Room)
        .using(source_sub)
        .on(Room.room_id)
        .when_matched_update(Room.floor.to(Room.floor))
        .returning(Room.room_id, Room.floor)
    )
    self_compiled = pg.compile(
        pg.merge(Room)
        .using(Room)
        .on(Room.room_id)
        .when_matched_update(Room.floor.to(Room.floor + 1))
    )
    assert updated_floor == orig_floor
    assert "t.floor + $1" in self_compiled.sql


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FULL JOIN into nested .into(Model) skips the outer-join nullability check and hydrates "
        "None into non-optional nested fields (_NestedRoomRow(room_id=None, number=None))"
    ),
)
async def test_full_join_nested_into_enforces_optional_types(
    dorm_seeded: DormSeededEnv,
) -> None:
    with pytest.raises(pg.QueryBuildError):
        await dorm_seeded.pool.all(
            pg.select(Booking)
            .join(
                Room,
                kind=pg.enums.JoinKind.FULL,
                on=(Booking.booking_id + 999) == Room.room_id,
            )
            .into(_BookingWithRequiredRoomRow)
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "insert_many(CleaningTask) skips CTI multi-table writable-CTE compilation and emits "
        "inherited parent columns into ops.cleaning_task, failing with PG 42703"
    ),
)
async def test_insert_many_on_cti_subtype_persists_parent_and_child_rows(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    task = CleaningTask(
        room_id=seed.rooms[0].room_id,
        summary="sweep hay",
        extra_towels=2,
        peanut_refill_kg=3,
    )
    inserted = await dorm_db.all(pg.insert_many(CleaningTask, [task]).returning(CleaningTask))
    assert len(inserted) == 1
    assert inserted[0].summary == "sweep hay"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Unbound read CTEs referenced inside EXISTS subqueries or Merge.using() are not hoisted "
        "into a WITH clause, failing on live PostgreSQL with 42P01 undefined_table"
    ),
)
async def test_unbound_ctes_in_exists_subquery_and_merge_are_hoisted(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    vip_guests = pg.cte(
        "vip_guests",
        pg.select(Guest).columns(Guest.guest_id).where(Guest.peanut_points > 50),
    )
    bookings = await dorm_db.all(
        pg.select(Booking).where(
            pg.exists(
                pg.select(vip_guests)
                .columns(vip_guests.col("guest_id"))
                .where(vip_guests.col("guest_id") == Booking.primary_guest_id)
            )
        )
    )
    assert len(bookings) >= 1

    cheap_rooms = pg.cte(
        "cheap_rooms",
        pg.select(Room).columns(Room.room_id, Room.floor).where(Room.floor == 1),
    )
    await dorm_db.execute(
        pg.merge(Room)
        .using(pg.select(cheap_rooms).columns(cheap_rooms.col("room_id"), cheap_rooms.col("floor")))
        .on(Room.room_id)
        .when_matched_update(Room.floor.to(pg.lit(1)))
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "on_conflict_do_update and Merge.when_matched_update allow overwriting immutable "
        "created_at stamp columns in live PostgreSQL despite Update.set() forbidding it"
    ),
)
async def test_upsert_and_merge_reject_overwriting_created_at_stamp(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    g0 = seed.guests[0]
    backdated = datetime(1999, 1, 1, tzinfo=UTC)

    upsert_rejected = False
    try:
        await dorm_db.one(
            pg.insert(Guest)
            .values(
                Guest(
                    email=g0.email,
                    first_name=g0.first_name,
                    last_name=g0.last_name,
                    species_type_id=g0.species_type_id,
                    country=g0.country,
                    loyalty_tier_type_id=g0.loyalty_tier_type_id,
                )
            )
            .on_conflict_do_update(Guest.email, created_at=backdated)
            .returning(Guest.created_at)
        )
    except pg.QueryBuildError:
        upsert_rejected = True

    merge_rejected = False
    try:
        await dorm_db.one(
            pg.merge(Guest)
            .using(pg.select(Guest).where(Guest.guest_id == g0.guest_id))
            .on(Guest.guest_id)
            .when_matched_update(Guest.created_at.to(pg.lit(backdated)))
            .returning(Guest.created_at)
        )
    except pg.QueryBuildError:
        merge_rejected = True

    assert upsert_rejected
    assert merge_rejected


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Update.from_().returning(Target.col) emits unqualified RETURNING booking_id when the "
        "FROM table shares the column name, failing on live PostgreSQL with 42702 ambiguous column"
    ),
)
async def test_update_from_returning_target_column_qualifies_ambiguous_name(
    dorm_db: TestDB,
) -> None:
    await seed_full_dorm(dorm_db)
    rows = await dorm_db.all(
        pg.update(Booking)
        .set(booking_status_type_id=BookingStatus.CANCELLED)
        .from_(Payment)
        .where(Payment.booking_id == Booking.booking_id)
        .returning(Booking.booking_id)
    )
    assert len(rows) >= 1


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Select.qualify() emits ambiguous outer column names for joined duplicate columns (42702) "
        "and references unprojected ORDER BY columns outside the _q subquery (42703)"
    ),
)
async def test_select_qualify_handles_joined_duplicate_columns_and_unprojected_order_by(
    dorm_seeded: DormSeededEnv,
) -> None:
    rn = pg.row_number().over(partition_by=[Room.floor], order_by=[Room.room_id.asc()])
    joined_rows = await dorm_seeded.pool.all(
        pg.select(Room)
        .join(Dormitory)
        .columns(Room.room_id, Room.dormitory_id, Dormitory.dormitory_id, Room.number)
        .qualify(rn == 1)
    )
    assert len(joined_rows) >= 1

    ordered_rows = await dorm_seeded.pool.all(
        pg.select(Room)
        .columns(Room.room_id, Room.number)
        .qualify(rn == 1)
        .order_by(Room.max_weight_kg.desc())
    )
    assert len(ordered_rows) >= 1


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lateral_jsonb().where().order_by() on an unprojected parent column emits ORDER BY _p.name "
        "while WITH _p omits name, failing on live PostgreSQL with 42703 undefined_column"
    ),
)
async def test_lateral_jsonb_filtered_order_by_unprojected_parent_column(
    dorm_seeded: DormSeededEnv,
) -> None:
    rows = await dorm_seeded.pool.all(
        pg.lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=[Room.room_id, Room.number],
            alias="rooms",
            parent_cols=[Dormitory.dormitory_id, Dormitory.code],
        )
        .where(Dormitory.country == "PT")
        .order_by(Dormitory.name.asc())
    )
    assert len(rows) >= 1


@pytest.mark.xfail(
    strict=True,
    reason="Select.join(..., on=..., require_using=True) ignores require_using=True and emits ON",
)
async def test_join_require_using_rejects_explicit_on_predicate(
    dorm_seeded: DormSeededEnv,
) -> None:
    with pytest.raises(pg.JoinLintError):
        await dorm_seeded.pool.all(
            pg.select(Room).join(
                Dormitory,
                on=Room.dormitory_id == Dormitory.dormitory_id,
                require_using=True,
            )
        )


@pytest.mark.xfail(
    strict=True,
    reason="Col == pg.lit(None) bypasses the == None guardrail and emits WHERE phone = NULL",
)
async def test_col_equality_with_lit_none_is_rejected(
    dorm_seeded: DormSeededEnv,
) -> None:
    with pytest.raises(TypeError):
        await dorm_seeded.pool.all(
            pg.select(Guest).where(Guest.phone == pg.lit(None, pg_type="text"))
        )
