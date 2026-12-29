# Bulk UNNEST inserts, O(1) = ANY($1) lookups, and ON CONFLICT DO UPDATE herd syncing.

import asyncio
from datetime import date

import pgdorm as pgd
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Dormitory,
    Guest,
    LoyaltyTier,
    Room,
    RoomCategory,
    Species,
)

SCHEMA = "ex_bulk_insert_and_upsert"

FLOOR_LAYOUT = (
    ("01", RoomCategory.BUNK, 2_000, 2),
    ("02", RoomCategory.POD, 3_500, 2),
    ("03", RoomCategory.PRIVATE, 6_000, 3),
    ("04", RoomCategory.PENTHOUSE, 9_000, 4),
)


async def outfit_dormitory(pool: pgd.Pool) -> Dormitory:
    # Create the Lisbon dormitory and insert all 12 rooms in one transaction (multi-row VALUES).
    async with pool.transaction() as tx:
        dorm = await tx.one(
            pgd.insert(Dormitory)
            .values(
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                )
            )
            .returning(Dormitory)
        )
        rooms = [
            Room(
                dormitory_id=dorm.dormitory_id,
                number=f"{floor}{suffix}",
                floor=floor,
                room_category_type_id=category,
                max_weight_kg=max_weight,
                max_guests=max_guests,
            )
            for floor in (1, 2, 3)
            for suffix, category, max_weight, max_guests in FLOOR_LAYOUT
        ]
        created = await tx.all(pgd.insert(Room).values(rooms).returning(Room))
    print(f"outfitted {len(created)} rooms ({created[0].number}..{created[-1].number})")
    # => outfitted 12 rooms (101..304)
    return dorm


async def import_and_sync_herd(pool: pgd.Pool) -> None:
    # insert(Guest).values(...) binds one array per column via UNNEST WITH ORDINALITY, so 3 or 3,000
    # share one SQL text and one prepared-statement entry in pg_stat_statements.
    bulk_insert = pgd.insert(Guest).values(
        [
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            ),
            Guest(
                email="koko@congo.org",
                first_name="Koko",
                last_name="Odzala",
                species_type_id=Species.FOREST,
                country="CG",
                loyalty_tier_type_id=LoyaltyTier.SILVER,
            ),
            Guest(
                email="bram@tundra.org",
                first_name="Bram",
                last_name="Pleistocene",
                species_type_id=Species.MAMMOTH,
                country="IS",
            ),
        ],
    )
    compiled_bulk = pool.compile(bulk_insert)
    inserted = await pool.execute(bulk_insert)
    print(f"imported {inserted} guests via UNNEST={'unnest(' in compiled_bulk.sql}")
    # => imported 3 guests via UNNEST=True

    # = ANY($1) keeps lookup SQL shape constant regardless of list length.
    herd_lookup = (
        pgd.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.first_name.asc())
    )
    compiled_lookup = pool.compile(herd_lookup)
    guests = await pool.all(herd_lookup)
    print(f"matched {[g.first_name for g in guests]} via ANY={'ANY($1)' in compiled_lookup.sql}")
    # => matched ['Bram', 'Jumbo'] via ANY=True

    # Travel agency sends refreshed profiles: update changed fields, preserve loyalty state.
    synced = await pool.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(
                    email="koko@congo.org",
                    first_name="Koko",
                    last_name="Odzala-Mbomo",
                    species_type_id=Species.FOREST,
                    country="CG",
                    phone="+242 06 555 010",
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                    country="MY",
                    phone=None,
                ),
            ],
        )
        .on_conflict_do_update(
            Guest.email,
            by_name=True,
            exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points),
        )
        .returning(Guest)
    )
    for g in synced:
        print(f"synced {g.full_name} [{g.loyalty_tier_type_id.name}] phone={g.phone}")
        # => synced Koko Odzala-Mbomo [SILVER] phone=+242 06 555 010
        # => synced Pip Kinabatangan [CALF] phone=None

    # Inline pgd.unnest(...) + auto-hoisted Update.from_(cte) applies batch bonuses in 1 RTT.
    bonus_src = pgd.unnest(
        email=["jumbo@savanna.org", "koko@congo.org"],
        bonus=[500, 750],
    ).as_("b")
    email_col = bonus_src.col("email", str)
    bonus_col = bonus_src.col("bonus", int)
    bonus_cte = pgd.cte(
        "bonus_batch",
        pgd.select(bonus_src).columns(email_col, bonus_col),
    )
    credited = await pool.all(
        pgd.update(Guest)
        .from_(bonus_cte)
        .set(peanut_points=Guest.peanut_points + bonus_cte[bonus_col])
        .where(Guest.email == bonus_cte[email_col])
        .returning(Guest.first_name, Guest.peanut_points)
    )
    credited_sorted = sorted(credited, key=lambda r: str(r[0]))
    print(f"credited via unnest+from_(cte): {[(r[0], r[1]) for r in credited_sorted]}")
    # => credited via unnest+from_(cte): [('Jumbo', 500), ('Koko', 750)]

    # Constant-shape bulk UPDATE ... FROM UNNEST via pgd.update_many().
    updated_batch = await pool.all(
        pgd.update_many(
            Guest,
            [
                {"email": "jumbo@savanna.org", "peanut_points": 550},
                {"email": "koko@congo.org", "peanut_points": 800},
            ],
            fields=(Guest.peanut_points,),
            key=Guest.email,
            by_name=True,
        ).returning(Guest.email, Guest.peanut_points)
    )
    assert sorted(updated_batch) == [("jumbo@savanna.org", 550), ("koko@congo.org", 800)]


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)


async def run(pool: pgd.Pool) -> None:
    await outfit_dormitory(pool)
    await import_and_sync_herd(pool)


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
