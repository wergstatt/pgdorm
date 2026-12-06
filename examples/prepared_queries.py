# Compile-once pg.prepare(), typed pg.param(), prepared DML pipelines, and ReadPool safety.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    Charge,
    ChargeKind,
    Guest,
)

SCHEMA = "ex_prepared_queries"

# 1a. Lambda shorthand: compact for single-column lookups.
GUEST_BY_EMAIL_FN = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))

# 1b. Typed pg.param(): PEP 747 TypeForm checked by ty & mypy against column types.
GUEST_BY_EMAIL = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("email", str)))

# Constant-shape array lookup (`= ANY($1)`): one prepared statement for 1 or 10,000 keys.
GUESTS_BY_EMAILS = pg.prepare(
    pg.select(Guest)
    .where(Guest.email.in_any(pg.param("emails", list[str])))
    .order_by(Guest.guest_id.asc())
)

# 2. Module-hoisted prepared DML fused into a 1-RTT transaction pipeline with pg.currval().
#    INSERT uses `lambda` placeholders inside `Model(...)`; UPDATE/SELECT use typed `pg.param()`.
INSERT_BOOKING = pg.prepare(
    lambda dorm_id, guest_id, stay, ref: (
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm_id,
                primary_guest_id=guest_id,
                stay=stay,
                reference_code=ref,
            )
        )
        .returning(Booking)
    )
)
INSERT_OPENING_CHARGE = pg.prepare(
    lambda desc, nights, rate: (
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=pg.currval(Booking.booking_id),
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description=desc,
                quantity=nights,
                unit_price=rate,
            )
        )
        .returning(Charge)
    )
)
AWARD_PEANUT_POINTS = pg.prepare(
    pg.update(Guest)
    .set(peanut_points=Guest.peanut_points + pg.param("bonus", int))
    .where(Guest.guest_id == pg.param("guest_id", int))
    .returning(Guest)
)


async def kiosk_lookup_prepared(pool: pg.Pool) -> None:
    # Bind positionally or by keyword; zero Python AST or Rust SQL compilation per call.
    async with pool.pipeline() as pipe:
        h_jumbo = pipe.add(GUEST_BY_EMAIL_FN.bind("jumbo@savanna.org"))
        h_pip = pipe.add(GUEST_BY_EMAIL.bind(email="pip@borneo.org"))
        h_both = pipe.add(GUESTS_BY_EMAILS.bind(emails=["jumbo@savanna.org", "pip@borneo.org"]))
    jumbo = h_jumbo.one()
    pip = h_pip.one()
    both = h_both.all()
    print(f"kiosk hits: {jumbo.full_name} & {pip.full_name} ({len(both)} via = ANY($1))")
    print(f"params={GUESTS_BY_EMAILS.param_names}")
    # => kiosk hits: Jumbo Kalahari & Pip Kinabatangan (2 via = ANY($1))
    # => params=('emails',)


async def prepared_dml_pipeline(pool: pg.Pool, dorm_id: int, guest_id: int) -> None:
    # BEGIN + INSERT booking + INSERT charge (currval) + UPDATE guest + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            INSERT_BOOKING.bind(
                dorm_id=dorm_id,
                guest_id=guest_id,
                stay=pg.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
                ref="KIOSK-701",
            )
        )
        h_charge = pipe.add(
            INSERT_OPENING_CHARGE.bind(
                desc="3-night express check-in",
                nights=3,
                rate=Decimal("110.00"),
            )
        )
        h_guest = pipe.add(AWARD_PEANUT_POINTS.bind(bonus=30, guest_id=guest_id))

    booking = h_booking.one()
    charge = h_charge.one()
    guest = h_guest.one()
    assert tr.rtts == 1
    print(
        f"express check-in {booking.reference_code}: EUR {charge.amount}, "
        f"{guest.first_name} now has {guest.peanut_points} pts "
        f"({tr.statement_count} stmts in {tr.rtts} RTT)"
    )
    # => express check-in KIOSK-701: EUR 330.00, Jumbo now has 30 pts (5 stmts in 1 RTT)


async def read_pool_type_safety(pool: pg.Pool) -> None:
    # pg.prepare(pg.select(...)) yields ReadPreparedQuery -> ReadBoundQuery, accepted by ReadPool.
    ro = pool.read_only()
    async with ro.trace() as tr:
        guest = await ro.one(GUEST_BY_EMAIL.bind(email="jumbo@savanna.org"))
    assert tr.rtts == 1
    print(f"ReadPool prepared hit: {guest.full_name} in {tr.rtts} RTT")
    # => ReadPool prepared hit: Jumbo Kalahari in 1 RTT


async def setup(pool: pg.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT2_TABLES)
    dorm, _, guests = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id, guests[0].guest_id


async def run(pool: pg.Pool, ctx: tuple[int, int]) -> None:
    dorm_id, guest_id = ctx
    await kiosk_lookup_prepared(pool)
    await prepared_dml_pipeline(pool, dorm_id, guest_id)
    await read_pool_type_safety(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
