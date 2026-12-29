# Lock-free TypeTable evolution: add and retire enum categories with zero DDL locks.

import asyncio
from datetime import date

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import Col
from schema import DATABASE_URL, Code, Dormitory, Region, Room, RoomCategory, RoomCategoryType

SCHEMA = "ex_type_table_evolution"


class V2:
    class RoomCategoryType(pgd.TypeTable, schema="core"):
        BUNK = 1
        POD = 2
        PRIVATE = 3
        PENTHOUSE = 4
        SUITE = 5


class V3:
    class RoomCategoryType(pgd.TypeTable, schema="core"):
        BUNK = 1
        PRIVATE = 3
        PENTHOUSE = 4
        SUITE = 5


class V2Tables:
    class Room(pgd.Table, schema="ops"):
        room_id: Col[int] = pgd.pk()
        dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        number: Col[Code]
        floor: Col[pgd.types.Int2]
        room_category_type_id: Col[V2.RoomCategoryType]
        max_weight_kg: Col[pgd.types.Int4] = pgd.col(default=6_000)
        max_guests: Col[pgd.types.Int2]
        amenities: Col[list[str]] = pgd.col(default_factory=list)
        out_of_service: Col[bool] = pgd.col(default=False)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.max_weight_kg >= 500),
                pgd.Check(cls.max_guests.between(1, 8)),
                pgd.Unique(cls.dormitory_id, cls.number),
                pgd.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )


class V3Tables:
    class Room(pgd.Table, schema="ops"):
        room_id: Col[int] = pgd.pk()
        dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        number: Col[Code]
        floor: Col[pgd.types.Int2]
        room_category_type_id: Col[V3.RoomCategoryType]
        max_weight_kg: Col[pgd.types.Int4] = pgd.col(default=6_000)
        max_guests: Col[pgd.types.Int2]
        amenities: Col[list[str]] = pgd.col(default_factory=list)
        out_of_service: Col[bool] = pgd.col(default=False)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.max_weight_kg >= 500),
                pgd.Check(cls.max_guests.between(1, 8)),
                pgd.Unique(cls.dormitory_id, cls.number),
                pgd.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )


async def add_category_lock_free(pool: pgd.Pool) -> None:
    # 1. Seed canonical V1 categories and three active rooms in Lisbon.
    await pool.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pool.one(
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
    await pool.execute(
        pgd.insert_many(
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

    # 2. Plan & apply V1 -> V2: adding SUITE is pure DML (SyncTypeTable, LockMode.NONE)
    #    — zero ALTER TYPE, zero ACCESS EXCLUSIVE lock.
    plan = await pgdm.plan_migration(pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room))
    locks = sorted({step.lock_mode.name for step in plan.steps})
    print(f"evolution plan: steps={len(plan.steps)}, locks={locks}")
    # => evolution plan: steps=1, locks=['NONE']

    await pgdm.sync_schema(
        pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room), title="add_suite_category"
    )
    suite = await pool.one(
        pgd.insert(V2Tables.Room)
        .values(
            V2Tables.Room(
                dormitory_id=dorm.dormitory_id,
                number="401",
                floor=4,
                room_category_type_id=V2.RoomCategoryType.SUITE,
                max_guests=4,
            )
        )
        .returning(V2Tables.Room)
    )
    print(f"added category: {suite.number}={suite.room_category_type_id.name}")
    # => added category: 401=SUITE

    # 3. Join Room -> RoomCategoryType via USING (room_category_type_id).
    rows = await pool.all(
        pgd.select(V2Tables.Room)
        .join(V2.RoomCategoryType)
        .columns(V2Tables.Room.number, V2.RoomCategoryType.code)
        .order_by(V2Tables.Room.number.asc())
    )
    board = ", ".join(f"{num}:{code}" for num, code in rows)
    print(f"board: {board}")
    # => board: 101:bunk, 201:pod, 301:private, 401:suite


async def retire_category_safely(pool: pgd.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring POD while room 201 still references it.
    try:
        await pgdm.sync_schema(
            pool,
            (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
            title="retire_pod_blocked",
            policy=pgdm.MigrationPolicy(allow_destructive=True),
        )
    except pgd.errors.RestrictViolationError as exc:
        print(f"orphan blocked: sqlstate={exc.sqlstate} table={exc.table_name}")
        # => orphan blocked: sqlstate=23001 table=room

    # 2. Reassign room 201 to PRIVATE, then sync V3 to prune POD with zero table rewrite.
    await pool.execute(
        pgd.update(V2Tables.Room)
        .set(room_category_type_id=V2.RoomCategoryType.PRIVATE)
        .where(V2Tables.Room.room_category_type_id == V2.RoomCategoryType.POD)
    )
    await pgdm.sync_schema(
        pool,
        (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
        title="retire_pod_category",
        policy=pgdm.MigrationPolicy(allow_destructive=True),
    )
    remaining = [
        cat.code
        for cat in await pool.all(
            pgd.select(V3.RoomCategoryType).order_by(V3.RoomCategoryType.pk.asc())
        )
    ]
    print(f"retired POD; active={remaining}")
    # => retired POD; active=['bunk', 'private', 'penthouse', 'suite']


async def run(pool: pgd.Pool) -> None:
    await add_category_lock_free(pool)
    await retire_category_safely(pool)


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
