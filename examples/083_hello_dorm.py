# Open The Elephant Dormitory and run basic create, read, update, and delete queries.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, LoyaltyTier, Species

SCHEMA = "ex_hello_dorm"


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)

    dorm = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.00"),
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    print(f"opened {dorm.name} (check-in {dorm.check_in:%H:%M})")
    # => opened The Elephant Dormitory — Lisbon (check-in 15:00)

    jumbo = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )
    print(f"checked in {jumbo.full_name} [{jumbo.species.name}] tier={jumbo.loyalty_tier.name}")
    # => checked in Jumbo Kalahari [SAVANNA] tier=CALF

    found = await pool.one(pg.select(Guest).where(Guest.guest_id == jumbo.guest_id))
    missing = await pool.one_or_none(pg.select(Guest).where(Guest.email == "ghost@tundra.org"))
    print(f"lookup: found={found.first_name}, missing={missing}")
    # => lookup: found=Jumbo, missing=None

    upgraded = await pool.one(
        pg.update(Guest)
        .set(loyalty_tier=LoyaltyTier.SILVER, peanut_points=500)
        .where(Guest.guest_id == jumbo.guest_id)
        .returning(Guest)
    )
    print(
        f"upgraded {upgraded.full_name} -> "
        f"{upgraded.loyalty_tier.name} ({upgraded.peanut_points} pts)"
    )
    # => upgraded Jumbo Kalahari -> SILVER (500 pts)

    deleted = await pool.execute(pg.delete(Guest).where(Guest.guest_id == jumbo.guest_id))
    print(f"checked out {deleted} guest")
    # => checked out 1 guest


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
