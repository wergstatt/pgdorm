"""Live joined-table (CTI) subtypes: aliases, joins, temporal joins and writes on the Dormitory.

`CleaningTask` stores `extra_towels` on `cleaning_task`; `summary` and `room_id` live on `task`.
"""

from datetime import date

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    CleaningTask,
    MaintenanceTask,
    MudBath,
    Room,
    RoomFixture,
    Task,
    TrunkShower,
)
from tests.test_support.factories import seed_full_dorm

pytestmark = pytest.mark.integration


async def test_aliased_subtype_reads_the_same_rows_as_the_plain_subtype(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    ct = CleaningTask.alias("ct")
    plain = await dorm_db.all(pg.select(CleaningTask).order_by(CleaningTask.task_id.asc()))
    aliased = await dorm_db.all(pg.select(ct).order_by(ct.task_id.asc()))
    assert plain
    assert aliased == plain
    by_summary = await dorm_db.all(pg.select(ct).where(ct.summary == plain[0].summary))
    assert by_summary == plain[:1]


async def test_two_aliases_pair_cleaning_tasks_of_the_same_room(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    room_id = seed.rooms[2].room_id
    await dorm_db.one(
        pg.insert(CleaningTask)
        .values(CleaningTask(room_id=room_id, summary="Polish trunk rails"))
        .returning(CleaningTask.task_id)
    )
    a, b = CleaningTask.alias("a"), CleaningTask.alias("b")
    pairs = await dorm_db.all(
        pg.select(a)
        .join(b, on=a.room_id == b.room_id)
        .where(a.task_id < b.task_id)
        .columns(a.summary, b.summary)
    )
    assert pairs == [("Restock bamboo pillows", "Polish trunk rails")]


async def test_rooms_join_only_their_cleaning_tasks(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    cleaned = await dorm_db.all(
        pg.select(Room).join(CleaningTask).columns(Room.room_id, CleaningTask.extra_towels)
    )
    assert cleaned == [(seed.rooms[2].room_id, 4)]

    ct = CleaningTask.alias("ct")
    every_room = await dorm_db.all(
        pg.select(Room)
        .join(ct, kind=pg.enums.JoinKind.LEFT)
        .columns(Room.room_id, ct.summary)
        .order_by(Room.room_id.asc())
    )
    assert len(every_room) == len(seed.rooms)
    # The room with only a maintenance task must not match the cleaning outer join.
    assert dict(every_room)[seed.rooms[3].room_id] is None
    assert dict(every_room)[seed.rooms[2].room_id] == "Restock bamboo pillows"


async def test_semi_and_anti_joins_filter_on_inherited_columns(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    pillows = CleaningTask.summary == "Restock bamboo pillows"
    with_task = await dorm_db.all(
        pg.select(Room).semi_join(CleaningTask, where=pillows).columns(Room.room_id)
    )
    without = await dorm_db.all(
        pg.select(Room).anti_join(CleaningTask, where=pillows).columns(Room.room_id)
    )
    assert with_task == [(seed.rooms[2].room_id,)]
    assert len(without) == len(seed.rooms) - 1


async def test_asof_join_onto_a_subtype_exposes_inherited_columns(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    latest = await dorm_db.all(
        pg.select(Room)
        .asof_join(CleaningTask, on_at=(pg.lit(2**62), CleaningTask.task_id))
        .allow_seq_scan(reason="four seeded tasks")
        .columns(Room.room_id, CleaningTask.summary, CleaningTask.extra_towels)
        .order_by(Room.room_id.asc())
    )
    assert (seed.rooms[2].room_id, "Restock bamboo pillows", 4) in latest
    assert (seed.rooms[3].room_id, None, None) in latest


async def test_subtype_update_and_delete_reach_inherited_columns(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)
    async with dorm_db.trace() as tr:
        restocked = await dorm_db.all(
            pg.update(CleaningTask)
            .set(extra_towels=9)
            .where(CleaningTask.summary == "Restock bamboo pillows")
            .returning(CleaningTask)
        )
    assert tr.rtts == 1
    assert [(t.summary, t.extra_towels) for t in restocked] == [("Restock bamboo pillows", 9)]

    gone = await dorm_db.all(
        pg.delete(CleaningTask)
        .where(CleaningTask.extra_towels == 9)
        .returning(CleaningTask.task_id, CleaningTask.summary)
    )
    assert [summary for _, summary in gone] == ["Restock bamboo pillows"]
    # The root row went too (no orphaned `task` still claiming to be a cleaning task).
    orphans = await dorm_db.all(pg.select(Task).where(Task.task_id == gone[0][0]))
    assert orphans == []
    assert len(await dorm_db.all(pg.select(MaintenanceTask))) == 1


async def test_open_multi_level_fixtures_overlap_roles_and_delete_through_the_root(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    room = seed.rooms[0]
    async with dorm_db.trace() as tr:
        spa = await dorm_db.one(
            pg.insert(MudBath)
            .values(
                MudBath(
                    room_id=room.room_id,
                    installed_on=date(2026, 4, 1),
                    capacity_liters=900,
                    mud_temp_c=41,
                )
            )
            .returning(MudBath)
        )
    assert tr.rtts == 1  # room_fixture + bath + mud_bath in one writable-CTE INSERT

    # Open CTI: the same fixture also plays the trunk-shower role.
    await dorm_db.execute(
        pg.insert_subtype(TrunkShower, room_fixture_id=spa.room_fixture_id, nozzle_count=6)
    )
    hot = MudBath.alias("hot")
    rows = await dorm_db.all(
        pg.select(Room)
        .join(hot)
        .columns(Room.room_id, hot.capacity_liters, hot.mud_temp_c)
        .where(hot.installed_on < date(2026, 5, 1))
    )
    assert rows == [(room.room_id, 900, 41)]
    assert [s.nozzle_count for s in await dorm_db.all(pg.select(TrunkShower))] == [6]

    gone = await dorm_db.execute(pg.delete(MudBath).where(MudBath.mud_temp_c > 30))
    assert gone == 1
    assert await dorm_db.all(pg.select(RoomFixture)) == []
    assert await dorm_db.all(pg.select(TrunkShower)) == []  # every role cascaded with the root
