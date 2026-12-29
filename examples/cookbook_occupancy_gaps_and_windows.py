# Cookbook: Windowed room-occupancy gaps, islands & revenue percentiles in 1 RTT.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    Room,
    RoomAssignment,
)

SCHEMA = "ex_cookbook_occupancy_gaps_and_windows"


async def seed_occupancy_schedule(
    pool: pgd.Pool, lisbon: Dormitory, rooms: list[Room], guests: list[Guest]
) -> None:
    # Seed four staggered stays on room 101 with intentional vacant gaps between islands.
    stays = [
        ("GAP-001", date(2026, 9, 1), date(2026, 9, 4), Decimal("360.00")),
        ("GAP-002", date(2026, 9, 4), date(2026, 9, 6), Decimal("240.00")),
        ("GAP-003", date(2026, 9, 9), date(2026, 9, 12), Decimal("450.00")),
        ("GAP-004", date(2026, 9, 14), date(2026, 9, 16), Decimal("240.00")),
    ]
    bookings = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lisbon.dormitory_id,
                    primary_guest_id=guests[i % len(guests)].guest_id,
                    stay=pgd.types.Range(lower=start, upper=end),
                    reference_code=ref,
                )
                for i, (ref, start, end, _) in enumerate(stays)
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pgd.insert_many(
            RoomAssignment,
            [
                RoomAssignment(room_id=rooms[0].room_id, stay=b.stay, booking_id=b.booking_id)
                for b in bookings
            ],
        )
    )
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description=f"Stay {b.reference_code}",
                    quantity=1,
                    unit_price=amt,
                )
                for b, (_, _, _, amt) in zip(bookings, stays, strict=True)
            ],
        )
    )


async def run_occupancy_analytics(pool: pgd.Pool) -> None:
    # 1. Single 1-RTT query: lag/lead gap detection, dense_rank, RANGE BETWEEN & coalesce/nullif.
    stay_start = pgd.func("lower", RoomAssignment.stay, returns=date)
    stay_end = pgd.func("upper", RoomAssignment.stay, returns=date)
    prev_end = pgd.fn.lag(stay_end).over(
        partition_by=RoomAssignment.room_id, order_by=stay_start.asc()
    )
    next_start = pgd.fn.lead(stay_start).over(
        partition_by=RoomAssignment.room_id, order_by=stay_start.asc()
    )
    gap_days = pgd.fn.coalesce(stay_start - prev_end, pgd.lit(0)).alias("gap_days")
    rev_rank = pgd.fn.dense_rank().over(order_by=Charge.amount.desc()).alias("rev_rank")
    cum_rev = (
        pgd.fn.sum(Charge.amount)
        .over(
            partition_by=RoomAssignment.room_id,
            order_by=stay_start.asc(),
            frame=pgd.fn.range_between(
                pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
                pgd.enums.FrameBoundKind.CURRENT_ROW,
            ),
        )
        .alias("cum_rev")
    )
    safe_ratio = pgd.fn.round(
        pgd.fn.coalesce(
            Charge.amount / pgd.fn.nullif((stay_end - stay_start).cast(Decimal), Decimal(0)),
            Decimal("0.00"),
        ),
        2,
    ).alias("per_night")
    full_frame = pgd.fn.rows_between(
        pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
        pgd.enums.FrameBoundKind.UNBOUNDED_FOLLOWING,
    )
    tier_bucket = pgd.fn.ntile(2).over(order_by=Charge.amount.asc()).alias("tier")
    second_ref = (
        pgd.fn.nth_value(Booking.reference_code, 2)
        .over(order_by=stay_start.asc(), frame=full_frame)
        .alias("second_ref")
    )

    win_q = (
        pgd.select(RoomAssignment)
        .join(Booking, require_using=True)
        .join(Charge, require_using=True)
        .columns(
            pgd.fn.upper(Booking.reference_code).alias("reference_code"),
            gap_days,
            next_start.alias("next_in"),
            rev_rank,
            cum_rev,
            safe_ratio,
            pgd.fn.lower(Booking.reference_code).alias("ref_lo"),
            tier_bucket,
            second_ref,
        )
        .order_by(stay_start.asc())
    )
    async with pool.trace() as tr:
        rows = await pool.all(win_q)
    assert tr.rtts == 1
    assert rows[0][6] == "gap-001" and rows[0][7] in (1, 2) and rows[0][8] == "GAP-002"
    print(f"occupancy timeline ({tr.rtts} RTT):")
    # => occupancy timeline (1 RTT):
    for ref, gap, next_in, rnk, cum, per_night, _, _, _ in rows:
        print(
            f"  {ref}: gap={gap}d next={next_in} rank={rnk} cum=EUR {cum} nightly={per_night:.0f}"
        )
        # =>   GAP-001: gap=0d next=2026-09-04 rank=2 cum=EUR 360.00 nightly=120
        # =>   GAP-002: gap=0d next=2026-09-09 rank=3 cum=EUR 600.00 nightly=120
        # =>   GAP-003: gap=3d next=2026-09-14 rank=1 cum=EUR 1050.00 nightly=150
        # =>   GAP-004: gap=2d next=None rank=3 cum=EUR 1290.00 nightly=120

    # 2. Discrete revenue percentiles (P50 & P90) in 1 RTT via percentile_disc.
    pct_q = pgd.select(Charge).columns(
        pgd.fn.percentile_disc(0.5, order_by=Charge.amount.asc()).alias("p50"),
        pgd.fn.percentile_disc(0.9, order_by=Charge.amount.asc()).alias("p90"),
    )
    async with pool.trace() as tr_pct:
        p50, p90 = await pool.one(pct_q)
    assert tr_pct.rtts == 1
    print(f"charge percentiles ({tr_pct.rtts} RTT): p50=EUR {p50} p90=EUR {p90}")
    # => charge percentiles (1 RTT): p50=EUR 240.00 p90=EUR 450.00


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT2_TABLES)
    lisbon, rooms, guests = await seed_lisbon_dorm(pool)
    await seed_occupancy_schedule(pool, lisbon, rooms, guests)


async def run(pool: pgd.Pool) -> None:
    await run_occupancy_analytics(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
