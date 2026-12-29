# Keyset pagination (seek_after/seek_before), EXPLAIN proofs, and 1:N Select.include() nesting.

import asyncio
from dataclasses import dataclass

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, Species

SCHEMA = "ex_keyset_pagination_plans"


@dataclass(frozen=True, kw_only=True, slots=True)
class RoomSummary:
    number: str
    floor: int


@dataclass(frozen=True, kw_only=True, slots=True)
class DormWithRooms:
    code: str
    rooms: list[RoomSummary]


async def paginate_guest_directory(pool: pgd.Pool) -> None:
    # Page 1: deterministic tie-breaker on `(last_name, guest_id)` matches the composite index.
    page1 = await pool.all(
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).limit(2)
    )
    print("page 1:", [g.full_name for g in page1])
    # => page 1: ['Ada Amboseli', 'Babar Celesteville']

    # Page 2+: `.seek_after(...)` compiles to a sound B-tree keyset predicate matching `.order_by()`
    # and stays O(log N) at page 10,000 with zero skipped/duplicated rows mid-scroll.
    page2_q = (
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after(page1[-1].last_name, page1[-1].guest_id)
        .limit(2)
        .tag("examples.guest_keyset_page")
    )
    page2 = await pool.all(page2_q)
    print("page 2:", [g.full_name for g in page2])
    # => page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    page3 = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after(page2[-1].last_name, page2[-1].guest_id)
        .limit(2)
    )
    print("page 3:", [g.full_name for g in page3])
    # => page 3: ['Dumbo Kinabatangan', 'Bram Pleistocene']

    # Bounded UI jumps can still use explicit OFFSET with a documented reason.
    offset_page = await pool.all(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(2)
        .offset(2, reason="small bounded admin preview")
    )
    print("offset page 2:", [g.full_name for g in offset_page])
    # => offset page 2: ['Jumbo Kalahari', 'Pip Kinabatangan']

    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(page2_q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Scan using ix__guest__last_name__guest_id__itmxwe on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Celesteville'::text, '5'::bigint))


async def nested_rooms_with_include(pool: pgd.Pool) -> None:
    # Select.include() hydrates nested 1:N child collections in 1 RTT without Cartesian row bloat.
    q_inc = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .where(Dormitory.code == "LIS")
        .into(DormWithRooms)
        .tag("examples.dorm_include_rooms")
    )
    dorm = await pool.one(q_inc)
    first_three = [r.number for r in dorm.rooms[:3]]
    print(f"include nested {len(dorm.rooms)} rooms (first 3: {first_three})")
    # => include nested 12 rooms (first 3: ['101', '102', '103'])


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    await seed_lisbon_dorm(pool)
    await pool.execute(
        pgd.insert_many(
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


async def run(pool: pgd.Pool) -> None:
    await paginate_guest_directory(pool)
    await nested_rooms_with_include(pool)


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
