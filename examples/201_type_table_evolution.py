# Lock-free TypeTable evolution: add, rename, and retire enum categories with zero DDL locks.

import asyncio
from datetime import date
from enum import IntEnum

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from schema import DATABASE_URL, Code, Dormitory, Region, Room, RoomCategory, RoomCategoryType

SCHEMA = "ex_type_table_evolution"


class RoomCategoryV2(IntEnum):
    BUNK = 1
    CAPSULE = 2
    PRIVATE = 3
    PENTHOUSE = 4
    SUITE = 5


class V2:
    class RoomCategoryType(pg.TypeTable, enum=RoomCategoryV2):
        room_category_type_id: Col[RoomCategoryV2] = pg.pk()


class V2Tables:
    class Room(pg.Table):
        room_id: Col[int] = pg.pk(default=pg.identity())
        dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: Col[Code]
        floor: Col[pg.Int2]
        room_category_type_id: Col[RoomCategoryV2]
        max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
        max_guests: Col[pg.Int2]
        amenities: Col[list[str]] = pg.col(default_factory=list)
        out_of_service: Col[bool] = pg.col(default=False)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )


async def add_and_rename_lock_free(pool: pg.Pool) -> None:
    # 1. Seed canonical V1 categories and three active rooms in Lisbon.
    await pool.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pool.one(
        pg.insert(Dormitory)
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
    await pool.execute(
        pg.insert_many(
            Room,
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="201",
                    floor=2,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="301",
                    floor=3,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=3,
                ),
            ],
        )
    )

    # 2. Plan V1 -> V2: adding SUITE and renaming POD -> CAPSULE is pure DML
    #    (SyncTypeTable, LockMode.NONE) — zero ALTER TYPE, zero ACCESS EXCLUSIVE lock.
    plan = await pgm.plan_migration(pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room))
    locks = sorted({step.lock_mode.name for step in plan.steps})
    print(f"evolution plan: steps={len(plan.steps)}, locks={locks}")
    # => evolution plan: steps=1, locks=['NONE']

    # 3. Apply the new category and immediately insert a SUITE room in the SAME tx!
    #    (Native PG ENUMs reject using a newly added value in the same tx with SQLSTATE 55P04.)
    async with pool.trace() as tr, pool.transaction() as tx:
        await tx.execute(
            pg.insert(V2.RoomCategoryType).values(
                V2.RoomCategoryType(
                    room_category_type_id=RoomCategoryV2.SUITE,
                    code="suite",
                )
            )
        )
        await tx.execute(
            pg.update(V2.RoomCategoryType)
            .set(code="capsule")
            .where(V2.RoomCategoryType.room_category_type_id == RoomCategoryV2.CAPSULE)
        )
        suite = await tx.one(
            pg.insert(V2Tables.Room)
            .values(
                V2Tables.Room(
                    dormitory_id=dorm.dormitory_id,
                    number="401",
                    floor=4,
                    room_category_type_id=RoomCategoryV2.SUITE,
                    max_guests=4,
                )
            )
            .returning(V2Tables.Room)
        )
    print(f"same-tx add+use: {suite.number}={suite.room_category_type_id.name} ({tr.rtts} RTTs)")
    # => same-tx add+use: 401=SUITE (4 RTTs)

    # 4. Room 201 still points to INT4 key 2 — now named CAPSULE with zero table rewrite.
    rows = await pool.all(
        pg.select(V2Tables.Room)
        .join(V2.RoomCategoryType)
        .columns(V2Tables.Room.number, V2.RoomCategoryType.code)
        .order_by(V2Tables.Room.number.asc())
    )
    board = ", ".join(f"{num}:{code}" for num, code in rows)
    print(f"board: {board}")
    # => board: 101:bunk, 201:capsule, 301:private, 401:suite


async def retire_category_safely(pool: pg.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring CAPSULE while room 201 still references it.
    try:
        await pool.execute(
            pg.delete(V2.RoomCategoryType).where(
                V2.RoomCategoryType.room_category_type_id == RoomCategoryV2.CAPSULE
            )
        )
    except pg.ForeignKeyViolationError as exc:
        print(f"orphan blocked: sqlstate={exc.sqlstate} table={exc.table_name}")
        # => orphan blocked: sqlstate=23503 table=room

    # 2. Reassign room 201 and DELETE CAPSULE atomically in 1 RTT — zero table rewrite.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.add(
            pg.update(V2Tables.Room)
            .set(room_category_type_id=RoomCategoryV2.PRIVATE)
            .where(V2Tables.Room.room_category_type_id == RoomCategoryV2.CAPSULE)
        )
        pipe.add(
            pg.delete(V2.RoomCategoryType).where(
                V2.RoomCategoryType.room_category_type_id == RoomCategoryV2.CAPSULE
            )
        )
    remaining = [
        code
        for (code,) in await pool.all(
            pg.select(V2.RoomCategoryType)
            .columns(V2.RoomCategoryType.code)
            .order_by(V2.RoomCategoryType.room_category_type_id.asc())
        )
    ]
    print(f"retired POD in {tr.rtts} RTT; active={remaining}")
    # => retired POD in 1 RTT; active=['bunk', 'private', 'penthouse', 'suite']


async def run(pool: pg.Pool) -> None:
    await add_and_rename_lock_free(pool)
    await retire_category_safely(pool)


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
