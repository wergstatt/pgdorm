# Field Note 8: Semi-joins & anti-joins — zero row duplication and NULL-safe exclusion.

import asyncio
from datetime import date

import pgdorm as pgd
from schema import (
    DATABASE_URL,
    Booking,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    SpeciesType,
)

SCHEMA = "ex_semi_and_anti_joins"


async def seed_shift(pool: pgd.Pool) -> None:
    await pool.create_all(
        Region,
        Dormitory,
        Guest,
        Booking,
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
    )

    iberia = await pool.one(
        pgd.insert(Region).values(Region(code="EU-IB", name="Iberia")).returning(Region)
    )
    lisbon_r = await pool.one(
        pgd.insert(Region)
        .values(Region(code="PT-LIS", name="Lisbon", parent_region_id=iberia.region_id))
        .returning(Region)
    )
    await pool.execute(
        pgd.insert(Region).values(
            Region(code="PT-OPO", name="Porto", parent_region_id=iberia.region_id)
        )
    )

    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=lisbon_r.region_id,
                code="LIS-01",
                name="Lisbon Harbour",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    guests = await pool.all(
        pgd.insert_many(
            Guest,
            [
                Guest(email="dumbo@herd.example", first_name="Dumbo", last_name="Circus"),
                Guest(email="babar@herd.example", first_name="Babar", last_name="Celesteville"),
                Guest(email="horton@herd.example", first_name="Horton", last_name="Who"),
            ],
        ).returning(Guest)
    )

    # Dumbo holds TWO checked-in bookings; Babar has one confirmed booking; Horton has none.
    await pool.execute(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guests[0].guest_id,
                    booking_status_type_id=BookingStatus.CHECKED_IN,
                    stay=pgd.types.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 4)),
                    reference_code="LIS-101",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guests[0].guest_id,
                    booking_status_type_id=BookingStatus.CHECKED_IN,
                    stay=pgd.types.Range(lower=date(2026, 6, 5), upper=date(2026, 6, 8)),
                    reference_code="LIS-102",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guests[1].guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    stay=pgd.types.Range(lower=date(2026, 6, 10), upper=date(2026, 6, 12)),
                    reference_code="LIS-103",
                ),
            ],
        )
    )


async def query_semi_and_anti_joins(pool: pgd.Pool) -> None:
    # 1. semi_join: Dumbo appears once even with two checked-in bookings (no DISTINCT hack).
    # 2. ~pgd.has(): composable NOT EXISTS expression (anti_join is shorthand for where(~has(...))).
    # 3. Self anti_join with Table.alias(): leaf regions with no children (NULL-safe).
    child_region = Region.alias("child_region")
    async with pool.pipeline() as pipe:
        h_checked_in = pipe.add(
            pgd.select(Guest)
            .semi_join(Booking, where=Booking.booking_status_type_id == BookingStatus.CHECKED_IN)
            .order_by(Guest.first_name.asc())
        )
        h_unbooked = pipe.add(
            pgd.select(Guest).where(~pgd.has(Guest, Booking)).order_by(Guest.first_name.asc())
        )
        h_leaves = pipe.add(
            pgd.select(Region)
            .anti_join(child_region, via=child_region.parent_region_id)
            .order_by(Region.code.asc())
        )
    print(f"checked_in_guests={[g.first_name for g in h_checked_in.all()]}")
    # => checked_in_guests=['Dumbo']
    print(f"unbooked_guests={[g.first_name for g in h_unbooked.all()]}")
    # => unbooked_guests=['Horton']
    print(f"leaf_regions={[r.code for r in h_leaves.all()]}")
    # => leaf_regions=['PT-LIS', 'PT-OPO']

    # 4. Planner proof: PostgreSQL flattens both into native joins (zero correlated SubPlan).
    anti_plan = await pool.explain(pgd.select(Guest).anti_join(Booking))
    has_native_anti = "Anti" in anti_plan.raw_json and "SubPlan" not in anti_plan.raw_json
    print(f"anti_has_native_join={has_native_anti}")
    # => anti_has_native_join=True


async def setup(pool: pgd.Pool) -> None:
    await seed_shift(pool)


async def run(pool: pgd.Pool) -> None:
    await query_semi_and_anti_joins(pool)


async def main() -> None:
    async with await pgd.Pool.connect(DATABASE_URL) as pool:
        await pool.drop_schema(SCHEMA, if_exists=True, cascade=True)
        await pool.create_schema(SCHEMA)
        async with await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA) as scoped:
            await setup(scoped)
            await run(scoped)


if __name__ == "__main__":
    asyncio.run(main())
