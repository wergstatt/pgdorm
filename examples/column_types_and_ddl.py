# TypeTables, TypeDecorator, UUIDv7 public_id, virtual columns, arrays, partial indexes & UNLOGGED.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Dormitory,
    Guest,
    Room,
    RoomAvailability,
    RoomCategory,
    Species,
    SpeciesType,
)

SCHEMA = "ex_column_types_and_ddl"


async def inspect_type_table_and_codecs(pool: pgd.Pool) -> None:
    # create_all seeds every TypeTable idempotently; LowerEmail normalizes addresses on bind & read.
    async with pool.pipeline() as pipe:
        h_species = pipe.add(pgd.select(SpeciesType).order_by(SpeciesType.pk.asc()))
        h_bram = pipe.add(
            pgd.insert(Guest)
            .values(
                Guest(
                    email="  Bram.Tundra@Pleistocene.ORG ",
                    first_name="Bram",
                    last_name="Pleistocene",
                    species_type_id=Species.MAMMOTH,
                    birth_date=date(1998, 12, 1),
                    reinforced_floor=True,
                    mud_bath_access=True,
                    pillow="glacier-foam",
                )
            )
            .returning(Guest)
        )
    species_rows = h_species.all()
    bram = h_bram.one()
    print("seeded species:", [row.code for row in species_rows])
    # => seeded species: ['savanna', 'forest', 'pygmy', 'mammoth']
    print(f"guest {bram.full_name}: email={bram.email} badge={bram.public_id}")
    # => guest Bram Pleistocene: email=bram.tundra@pleistocene.org badge=<UUIDv7>
    print(
        f"prefs: reinforced={bram.reinforced_floor}, "
        f"mud_bath={bram.mud_bath_access}, pillow={bram.pillow}"
    )
    # => prefs: reinforced=True, mud_bath=True, pillow=glacier-foam

    # Lookup works with any casing because LowerEmail transforms filter parameters too.
    looked_up = await pool.one(
        pgd.select(Guest).where(Guest.email == "BRAM.TUNDRA@PLEISTOCENE.ORG")
    )
    print(f"case-insensitive email hit: {looked_up.guest_id == bram.guest_id}")
    # => case-insensitive email hit: True


async def query_arrays_and_partial_index(pool: pgd.Pool) -> None:
    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.50"),
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    rooms = await pool.all(
        pgd.insert(Room)
        .values(
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="301",
                    floor=3,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_weight_kg=9_500,
                    max_guests=4,
                    amenities=["reinforced_floor", "mud_spa", "river_view"],
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="302",
                    floor=3,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_weight_kg=9_500,
                    max_guests=4,
                    amenities=["reinforced_floor", "mud_spa"],
                    out_of_service=True,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_weight_kg=2_000,
                    max_guests=2,
                    amenities=["peanut_bin"],
                ),
            ],
        )
        .returning(Room)
    )

    # Filter matches the partial index (`out_of_service IS FALSE`) + array containment (@>).
    open_penthouses = (
        pgd.select(Room)
        .where(
            (Room.dormitory_id == dorm.dormitory_id)
            & (Room.room_category_type_id == RoomCategory.PENTHOUSE)
            & Room.out_of_service.is_false()
            & Room.amenities.contains(["mud_spa"])
        )
        .order_by(Room.number.asc())
    )
    matches = await pool.all(open_penthouses)
    print("available mud-spa penthouses:", [r.number for r in matches])
    # => available mud-spa penthouses: ['301']

    partial_idx = next(i.name for i in Room.__pg_resolved_indexes__ if i.where_sql is not None)
    plan = await pool.explain(open_penthouses, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_uses_index(partial_idx)
    print(f"planner used partial index: {partial_idx in plan.summary()}")
    # => planner used partial index: True

    # Ephemeral UNLOGGED cache table skips WAL overhead for rebuildable availability lookups.
    async with pool.pipeline() as pipe:
        pipe.add(
            pgd.insert(RoomAvailability).values(
                RoomAvailability(
                    room_id=rooms[0].room_id,
                    available_on=date(2026, 7, 1),
                    is_available=True,
                )
            )
        )
        h_cached = pipe.add(
            pgd.select(RoomAvailability).where(RoomAvailability.room_id == rooms[0].room_id)
        )
    cached = h_cached.one()
    print(f"unlogged cache hit: available={cached.is_available}")
    # => unlogged cache hit: available=True


async def run(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES, RoomAvailability)
    await inspect_type_table_and_codecs(pool)
    await query_arrays_and_partial_index(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
