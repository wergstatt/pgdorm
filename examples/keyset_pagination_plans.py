# Row-value keyset pagination, index-verified EXPLAIN plans, and LATERAL JSONB nesting.

import asyncio
import json

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, Species

SCHEMA = "ex_keyset_pagination_plans"


async def paginate_guest_directory(pool: pg.Pool) -> None:
    # Page 1: deterministic tie-breaker on `(last_name, guest_id)` matches `idx_guest_directory`.
    page1 = await pool.all(
        pg.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(2)
    )
    print("page 1:", [g.full_name for g in page1])
    # => page 1: ['Ada Amboseli', 'Babar Celesteville']

    # Page 2+: row-value tuple comparison `(last_name, guest_id) > ($1, $2)` stays O(log N)
    # at page 10,000 and never skips/duplicates rows when new guests check in mid-scroll.
    cursor = (page1[-1].last_name, page1[-1].guest_id)
    page2_q = (
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > cursor)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(2)
        .tag("examples.guest_keyset_page")
    )
    page2 = await pool.all(page2_q)
    print("page 2:", [g.full_name for g in page2])
    # => page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    cursor2 = (page2[-1].last_name, page2[-1].guest_id)
    page3 = await pool.all(
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > cursor2)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(2)
    )
    print("page 3:", [g.full_name for g in page3])
    # => page 3: ['Dumbo Kinabatangan', 'Bram Pleistocene']

    # Bounded UI jumps can still use explicit OFFSET with a documented reason.
    offset_page = await pool.all(
        pg.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(2)
        .offset(2, reason="small bounded admin preview")
    )
    print("offset page 2:", [g.full_name for g in offset_page])
    # => offset page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(page2_q, disable_seqscan=True)
    plan.assert_uses_index(dir_idx)
    print(f"keyset query hit composite index: {dir_idx in plan.summary()}")
    # => keyset query hit composite index: True


async def nested_rooms_with_lateral_jsonb(pool: pg.Pool) -> None:
    # LATERAL JSONB aggregates child rooms directly in PostgreSQL without Cartesian bloat.
    q_lat = (
        pg.lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=[("number", "number"), ("floor", "floor")],
            alias="rooms_json",
            child_order_by=(Room.number.asc(),),
        )
        .where(Dormitory.code == "LIS")
        .tag("examples.dorm_lateral_rooms")
    )
    rows = await pool.all(q_lat)
    raw_rooms = rows[0][-1]
    rooms_list = json.loads(raw_rooms) if isinstance(raw_rooms, str) else raw_rooms
    assert isinstance(rooms_list, list)
    first_three = [r["number"] for r in rooms_list[:3] if isinstance(r, dict)]
    print(f"lateral_jsonb nested {len(rooms_list)} rooms (first 3: {first_three})")
    # => lateral_jsonb nested 12 rooms (first 3: ['101', '102', '103'])
    # Use pg.lateral_json() for streaming plain JSON (json_agg) when JSONB indexing is unneeded.
    assert (
        "json_agg("
        in pg.compile(
            pg.lateral_json(
                Dormitory,
                Room,
                on=(Dormitory.dormitory_id, Room.dormitory_id),
                fields=[("number", "number")],
                alias="rooms_json",
            )
        ).sql
    )


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    await seed_lisbon_dorm(pool)
    await pool.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="ada@savanna.org",
                    first_name="Ada",
                    last_name="Amboseli",
                    species_type_id=Species.SAVANNA,
                ),
                Guest(
                    email="babar@forest.org",
                    first_name="Babar",
                    last_name="Celesteville",
                    species_type_id=Species.FOREST,
                ),
                Guest(
                    email="dumbo@pygmy.org",
                    first_name="Dumbo",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                ),
            ],
        )
    )


async def run(pool: pg.Pool) -> None:
    await paginate_guest_directory(pool)
    await nested_rooms_with_lateral_jsonb(pool)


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
