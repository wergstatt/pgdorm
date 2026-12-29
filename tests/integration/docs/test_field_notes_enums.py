"""Live PostgreSQL 18 verification for Field Note 2 (TypeTable vs. native ENUM evolution)."""

from datetime import date

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategory, RoomCategoryType
from type_table_evolution import V2, V3, V2Tables, V3Tables


@pytest.mark.pg(">=18")
async def test_field_note_type_table_lock_free_evolution(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pg_db.one(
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
    await pg_db.execute(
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

    # 1. V1 -> V2 diff is a single lock-free SyncTypeTable step (LockMode.NONE).
    v2_tables = (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room)
    plan = await pgdm.plan_migration(pg_db, v2_tables)
    assert len(plan.steps) == 1
    assert plan.steps[0].lock_mode is pgdm.LockMode.NONE

    await pgdm.sync_schema(pg_db, v2_tables, title="add_suite_category")
    suite = await pg_db.one(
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
    assert suite.room_category_type_id is V2.RoomCategoryType.SUITE

    # 2. Removing POD while room 201 references it is blocked by PostgreSQL's FK!
    v3_tables = (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room)
    with pytest.raises(pgd.errors.RestrictViolationError):
        await pgdm.sync_schema(
            pg_db,
            v3_tables,
            title="retire_blocked",
            policy=pgdm.MigrationPolicy(allow_destructive=True),
        )

    # 3. Reassign room 201 and sync V3 to prune POD cleanly.
    await pg_db.execute(
        pgd.update(V2Tables.Room)
        .set(room_category_type_id=V2.RoomCategoryType.PRIVATE)
        .where(V2Tables.Room.room_category_type_id == V2.RoomCategoryType.POD)
    )
    await pgdm.sync_schema(
        pg_db,
        v3_tables,
        title="retire_pod_category",
        policy=pgdm.MigrationPolicy(allow_destructive=True),
    )
    remaining = await pg_db.all(
        pgd.select(V3.RoomCategoryType).order_by(V3.RoomCategoryType.pk.asc())
    )
    assert [r.code for r in remaining] == ["bunk", "private", "penthouse", "suite"]
