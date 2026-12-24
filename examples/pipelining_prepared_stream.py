# 1-RTT pipelines, currval, compile-once pg.prepare() (E7), ReadPool, and row streaming (E6).

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from pgdorm.typing import ReadPipeline
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    Room,
)

SCHEMA = "ex_pipelining_prepared_stream"

# E7: compile the AST & Rust SQL once at import time, then bind arguments at zero compile cost.
FIND_GUEST_BY_EMAIL = pgd.prepare(lambda email: pgd.select(Guest).where(Guest.email == email))


async def load_desk_in_one_rtt(pool: pgd.Pool, dorm_id: int) -> None:
    # Pipeline three independent queries (including pipe.get()) into one TCP flush / Sync = 1 RTT.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_dorm = pipe.get(Dormitory, dorm_id)
        h_rooms = pipe.add(
            pgd.select(Room).where(Room.dormitory_id == dorm_id).order_by(Room.number.asc())
        )
        h_guests = pipe.add(pgd.select(Guest).order_by(Guest.guest_id.asc()))

    dorm = h_dorm.one()
    print(
        f"desk loaded {dorm.code}: {len(h_rooms.all())} rooms, "
        f"{len(h_guests.all())} guests in {tr.rtts} RTT"
    )
    # => desk loaded LIS: 12 rooms, 3 guests in 1 RTT


async def book_and_bill_in_one_rtt(pool: pgd.Pool, dorm_id: int, guest_id: int) -> None:
    # BEGIN + INSERT booking + INSERT charge referencing currval(booking_id) + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            pgd.insert(Booking)
            .values(
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pgd.Range(lower=date(2026, 9, 1), upper=date(2026, 9, 4)),
                    reference_code="PIPE-901",
                )
            )
            .returning(Booking)
        )
        h_charge = pipe.add(
            pgd.insert(Charge)
            .values(
                Charge(
                    booking_id=pgd.currval(Booking.booking_id),
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="3-night savanna stay",
                    quantity=3,
                    unit_price=Decimal("110.00"),
                )
            )
            .returning(Charge)
        )

    booking = h_booking.one()
    charge = h_charge.one()
    print(
        f"booked {booking.reference_code} + charged EUR {charge.amount} "
        f"({tr.statement_count} stmts in {tr.rtts} RTT)"
    )
    # => booked PIPE-901 + charged EUR 330.00 (4 stmts in 1 RTT)


async def prepared_readonly_and_streaming(pool: pgd.Pool) -> None:
    # ReadPool + ReadPipeline enforce BEGIN READ ONLY and batch prepared/exists/scalar in 1 RTT.
    ro = pool.read_only()
    async with ro.trace() as tr, ro.pipeline() as rpipe:
        read_pipe: ReadPipeline = rpipe
        h_jumbo = read_pipe.add(FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org"))
        h_has_jumbo = read_pipe.exists(Guest.email, "jumbo@savanna.org")
        h_room_cnt = read_pipe.scalar(pgd.select(Room).columns(pgd.count()))
    jumbo = h_jumbo.one()
    print(
        f"prepared ReadPipeline hit: {jumbo.full_name} "
        f"(exists={h_has_jumbo.one()}, rooms={h_room_cnt.one()}) in {tr.rtts} RTT"
    )
    # => prepared ReadPipeline hit: Jumbo Kalahari (exists=True, rooms=12) in 1 RTT

    # E6: stream rooms incrementally in fixed server-side portal chunks without buffering all rows.
    batch_sizes: list[int] = []
    async for batch in ro.stream(pgd.select(Room).order_by(Room.number.asc()), batch_size=5):
        batch_sizes.append(len(batch))
    print(f"streamed 12 rooms in batches: {batch_sizes}")
    # => streamed 12 rooms in batches: [5, 5, 2]

    # Early break cleanly closes the server portal without poisoning the pool.
    first_chunk: list[str] = []
    async for batch in ro.stream(pgd.select(Room).order_by(Room.number.asc()), batch_size=3):
        first_chunk = [r.number for r in batch]
        break
    print(f"early-break stream peeked: {first_chunk}")
    # => early-break stream peeked: ['101', '102', '103']


async def setup(pool: pgd.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT2_TABLES)
    dorm, _, guests = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id, guests[0].guest_id


async def run(pool: pgd.Pool, ctx: tuple[int, int]) -> None:
    dorm_id, guest_id = ctx
    await load_desk_in_one_rtt(pool, dorm_id)
    await book_and_bill_in_one_rtt(pool, dorm_id, guest_id)
    await prepared_readonly_and_streaming(pool)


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
