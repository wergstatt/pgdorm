# Auto JOIN USING, role-named ON joins, JoinLintError, M2M links, and 2-RTT split_load folios.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    BookingGuest,
    Charge,
    ChargeKind,
    ChargeKindType,
    Dormitory,
    Guest,
    Species,
)

SCHEMA = "ex_joins_and_folios"


async def create_group_bookings(
    pool: pg.Pool, dorm: Dormitory, guests: list[Guest]
) -> list[Booking]:
    jumbo, pip, bram = guests
    calf = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="nala@savanna.org",
                first_name="Nala",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )

    bookings = await pool.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13)),
                    reference_code="HERD-101",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bram.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 11), upper=date(2026, 7, 14)),
                    reference_code="HERD-102",
                ),
            ],
        ).returning(Booking)
    )
    b_jumbo, b_bram = bookings

    # Link table (`booking_guest`) tracks co-travellers with its own PK + UNIQUE(booking, guest).
    await pool.execute(
        pg.insert_many(
            BookingGuest,
            [
                BookingGuest(booking_id=b_jumbo.booking_id, guest_id=jumbo.guest_id),
                BookingGuest(booking_id=b_jumbo.booking_id, guest_id=calf.guest_id),
                BookingGuest(booking_id=b_bram.booking_id, guest_id=bram.guest_id),
                BookingGuest(booking_id=b_bram.booking_id, guest_id=pip.guest_id),
            ],
        )
    )

    # Stored generated column `Charge.amount = quantity * unit_price` is computed by PostgreSQL.
    await pool.execute(
        pg.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b_jumbo.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Private suite (3 nights)",
                    quantity=3,
                    unit_price=Decimal("120.00"),
                ),
                Charge(
                    booking_id=b_jumbo.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanut bucket",
                    quantity=4,
                    unit_price=Decimal("7.50"),
                ),
                Charge(
                    booking_id=b_bram.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Glacier mud soak",
                    quantity=1,
                    unit_price=Decimal("85.00"),
                ),
            ],
        )
    )
    return bookings


async def demonstrate_joins_and_split_load(pool: pg.Pool) -> None:
    # Symmetric FKs auto-emit `JOIN ... USING`; `via=` disambiguates multiple FKs to Guest.
    using_q = (
        pg.select(BookingGuest)
        .join(Booking, require_using=True)
        .join(Guest, via=BookingGuest.guest_id, require_using=True)
        .columns(Booking.reference_code, Guest.full_name)
        .order_by(Booking.reference_code.asc(), Guest.first_name.asc())
    )
    primary_q = (
        pg.select(Booking)
        .join(Guest)
        .columns(Booking.reference_code, Guest.full_name)
        .order_by(Booking.reference_code.asc())
    )
    async with pool.pipeline() as pipe:
        h_roster = pipe.add(using_q)
        h_primary = pipe.add(primary_q)

    print(f"symmetric join uses USING: {'USING' in pool.compile(using_q).sql}")
    # => symmetric join uses USING: True
    for ref, full_name in h_roster.all():
        print(f"  {ref} -> {full_name}")
        # =>   HERD-101 -> Jumbo Kalahari
        # =>   HERD-101 -> Nala Kalahari
        # =>   HERD-102 -> Bram Pleistocene
        # =>   HERD-102 -> Pip Kinabatangan

    # Role-named FK (`primary_guest_id` != `guest_id`) falls back to `ON`; `require_using=True`
    # fails loudly via JoinLintError so asymmetric joins are always deliberate.
    try:
        pg.compile(pg.select(Booking).join(Guest, require_using=True))
    except pg.JoinLintError:
        print("role-named FK rejected by require_using=True (JoinLintError)")
        # => role-named FK rejected by require_using=True (JoinLintError)

    print("primary guests:", h_primary.all())
    # => primary guests: [('HERD-101', 'Jumbo Kalahari'), ('HERD-102', 'Bram Pleistocene')]

    # Load bookings + charges + co-travellers under REPEATABLE READ in 2 RTTs, zero Cartesian bloat.
    charges_rel = pg.SplitRelation(
        name="charges",
        child_table=Charge,
        child_fk=Charge.booking_id,
        parent_key=Booking.booking_id,
        order_by=(Charge.charge_id.asc(),),
    )
    members_rel = pg.SplitRelation(
        name="members",
        child_table=BookingGuest,
        child_fk=BookingGuest.booking_id,
        parent_key=Booking.booking_id,
    )
    async with pool.trace() as tr:
        result = await pool.split_load(
            pg.select(Booking).order_by(Booking.reference_code.asc()),
            relations=(charges_rel, members_rel),
        )
    print(f"split_load fetched {len(result.parents)} bookings in {tr.rtts} RTTs")
    # => split_load fetched 2 bookings in 2 RTTs

    # Join Charge -> ChargeKindType to inspect human-readable lookup codes alongside totals.
    for booking in result.parents:
        charges = result.for_parent(charges_rel, booking.booking_id)
        members = result.for_parent(members_rel, booking.booking_id)
        total = sum((c.amount for c in charges), Decimal("0.00"))
        print(
            f"  {booking.reference_code}: {len(members)} guest(s), "
            f"{len(charges)} charge(s), folio EUR {total}"
        )
        # =>   HERD-101: 2 guest(s), 2 charge(s), folio EUR 390.00
        # =>   HERD-102: 2 guest(s), 1 charge(s), folio EUR 85.00

    charge_codes = await pool.all(
        pg.select(Charge)
        .join(ChargeKindType)
        .columns(ChargeKindType.code, Charge.amount)
        .order_by(Charge.charge_id.asc())
    )
    print("charges:", [(code, str(amt)) for code, amt in charge_codes])
    # => charges: [('nightly_rate', '360.00'), ('peanut_bar', '30.00'), ('mud_spa', '85.00')]


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(*ACT2_TABLES)
    dorm, _, guests = await seed_lisbon_dorm(pool)
    await create_group_bookings(pool, dorm, guests)


async def run(pool: pg.Pool) -> None:
    await demonstrate_joins_and_split_load(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
