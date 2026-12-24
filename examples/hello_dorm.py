# Open The Elephant Dormitory and run basic create, read, update, and delete queries.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, LoyaltyTier, Species

SCHEMA = "ex_hello_dorm"


async def open_dormitory(pool: pgd.Pool) -> Dormitory:
    # Insert the flagship Lisbon dormitory and hydrate the created row via RETURNING.
    dorm = await pool.one(
        pgd.insert(Dormitory)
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
    return dorm


async def check_in(pool: pgd.Pool) -> Guest:
    # Check in a savanna elephant guest; PostgreSQL populates defaults and VIRTUAL full_name.
    jumbo = await pool.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )
    print(
        f"checked in {jumbo.full_name} [{jumbo.species_type_id.name}] "
        f"tier={jumbo.loyalty_tier_type_id.name}"
    )
    # => checked in Jumbo Kalahari [SAVANNA] tier=CALF
    return jumbo


async def look_up(pool: pgd.Pool, guest_id: int) -> None:
    # Pipeline two guest lookups (one hit, one miss) in a single round trip.
    async with pool.pipeline() as pipe:
        h_found = pipe.add(pgd.select(Guest).where(Guest.guest_id == guest_id))
        h_missing = pipe.add(pgd.select(Guest).where(Guest.email == "ghost@tundra.org"))
    found = h_found.one()
    missing = next(iter(h_missing.all()), None)
    print(f"lookup: found={found.first_name}, missing={missing}")
    # => lookup: found=Jumbo, missing=None


async def upgrade_and_check_out(pool: pgd.Pool, guest_id: int) -> None:
    # Upgrade loyalty tier and peanut points with RETURNING, then delete the checked-out guest.
    upgraded = await pool.one(
        pgd.update(Guest)
        .set(loyalty_tier_type_id=LoyaltyTier.SILVER, peanut_points=500)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )
    print(
        f"upgraded {upgraded.full_name}: {upgraded.loyalty_tier_type_id.name}, "
        f"{upgraded.peanut_points} pts"
    )
    # => upgraded Jumbo Kalahari: SILVER, 500 pts

    deleted = await pool.execute(pgd.delete(Guest).where(Guest.guest_id == guest_id))
    print(f"checked out {deleted} guest")
    # => checked out 1 guest


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)


async def run(pool: pgd.Pool) -> None:
    await open_dormitory(pool)
    jumbo = await check_in(pool)
    await look_up(pool, jumbo.guest_id)
    await upgrade_and_check_out(pool, jumbo.guest_id)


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
