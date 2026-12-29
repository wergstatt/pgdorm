# WITHOUT OVERLAPS temporal keys preventing double bookings and overlapping seasonal rates.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    Dormitory,
    Guest,
    Rate,
    Room,
    RoomAssignment,
    RoomCategory,
)

SCHEMA = "ex_temporal_bookings"


async def guard_room_assignments(
    pool: pgd.Pool, dorm: Dormitory, penthouse: Room, guests: list[Guest]
) -> None:
    jumbo, pip, bram = guests
    # Half-open [check_in, check_out) date ranges let back-to-back guests share a turnover day.
    july_10_to_13 = pgd.types.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13))
    july_13_to_16 = pgd.types.Range(lower=date(2026, 7, 13), upper=date(2026, 7, 16))
    july_12_to_14 = pgd.types.Range(lower=date(2026, 7, 12), upper=date(2026, 7, 14))

    b1, b2, b3 = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=july_10_to_13,
                    reference_code="TMP-001",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=pip.guest_id,
                    stay=july_13_to_16,
                    reference_code="TMP-002",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bram.guest_id,
                    stay=july_12_to_14,
                    reference_code="TMP-003",
                ),
            ],
        ).returning(Booking)
    )

    # Adjacent stay starting on July 13 succeeds because [10, 13) and [13, 16) do not overlap.
    async with pool.pipeline() as pipe:
        pipe.add(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id, stay=july_10_to_13, booking_id=b1.booking_id
                )
            )
        )
        pipe.add(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id, stay=july_13_to_16, booking_id=b2.booking_id
                )
            )
        )
    print(f"room {penthouse.number} booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)")
    # => room 304 booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)

    # Bram tries to book [Jul 12, Jul 14) on the same room — rejected by WITHOUT OVERLAPS.
    try:
        await pool.execute(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id,
                    stay=july_12_to_14,
                    booking_id=b3.booking_id,
                )
            )
        )
    except pgd.errors.ExclusionViolationError as err:
        print(f"blocked: sqlstate={err.sqlstate} constraint={err.constraint_name}")
        # => blocked: sqlstate=23P01 constraint=tu__room_assignment__room_id__stay__qpzdqk

    # The front desk moves Bram to [Jul 16, Jul 18): pgdorm re-stamps the opt-in `updated_at`
    # (`SET ..., updated_at = now()`) while the server-set `created_at` never changes.
    moved = await pool.one(
        pgd.update(Booking)
        .set(stay=pgd.types.Range(lower=date(2026, 7, 16), upper=date(2026, 7, 18)))
        .where(Booking.booking_id == b3.booking_id)
        .returning(Booking)
    )
    kept, restamped = moved.created_at == b3.created_at, moved.updated_at > b3.updated_at
    print(f"amended {moved.reference_code}: created_at kept={kept}, updated_at moved={restamped}")
    # => amended TMP-003: created_at kept=True, updated_at moved=True

    # Overlap search (`&&`) hits the GiST temporal unique index directly.
    conflicts_q = (
        pgd.select(RoomAssignment)
        .join(Booking, require_using=True)
        .columns(Booking.reference_code, RoomAssignment.stay)
        .where(
            (RoomAssignment.room_id == penthouse.room_id)
            & RoomAssignment.stay.overlaps(july_12_to_14)
        )
        .order_by(Booking.reference_code.asc())
    )
    conflicts = await pool.all(conflicts_q)
    print("conflicting bookings:", [ref for ref, _ in conflicts])
    # => conflicting bookings: ['TMP-001', 'TMP-002']

    tuq_name = RoomAssignment.__pg_resolved_temporal__[0].name
    assert tuq_name is not None
    plan = await pool.explain(conflicts_q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_uses_index(tuq_name)
    print(f"overlap query used temporal unique index: {tuq_name in plan.summary()}")
    # => overlap query used temporal unique index: True


async def guard_seasonal_rates(pool: pgd.Pool, dorm: Dormitory) -> None:
    # Publish adjacent Summer and Autumn rates without overlap under PG 18 TemporalUnique.
    summer = pgd.types.Range(lower=date(2026, 6, 1), upper=date(2026, 9, 1))
    autumn = pgd.types.Range(lower=date(2026, 9, 1), upper=date(2026, 12, 1))
    overlapping_august = pgd.types.Range(lower=date(2026, 8, 15), upper=date(2026, 9, 15))

    await pool.execute(
        pgd.insert_many(
            Rate,
            [
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=summer,
                    nightly_price=Decimal("240.00"),
                ),
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=autumn,
                    nightly_price=Decimal("180.00"),
                ),
            ],
        )
    )
    print("published non-overlapping Summer (240.00) and Autumn (180.00) rates")
    # => published non-overlapping Summer (240.00) and Autumn (180.00) rates

    # Confirm PostgreSQL rejects an overlapping August-September rate with SQLSTATE 23P01.
    try:
        await pool.execute(
            pgd.insert(Rate).values(
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=overlapping_august,
                    nightly_price=Decimal("299.00"),
                )
            )
        )
    except pgd.errors.ExclusionViolationError as err:
        print(f"overlapping seasonal rate blocked: {err.sqlstate}")
        # => overlapping seasonal rate blocked: 23P01


async def setup(pool: pgd.Pool) -> tuple[Dormitory, Room, list[Guest]]:
    await pool.create_all(*ACT2_TABLES)
    dorm, rooms, guests = await seed_lisbon_dorm(pool)
    penthouse = next(r for r in rooms if r.number == "304")
    return dorm, penthouse, guests


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, Room, list[Guest]]) -> None:
    dorm, penthouse, guests = ctx
    await guard_room_assignments(pool, dorm, penthouse, guests)
    await guard_seasonal_rates(pool, dorm)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
