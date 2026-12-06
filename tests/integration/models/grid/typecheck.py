from datetime import date
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Bath,
    CleaningTask,
    RoomFixture,
    Task,
    TaskKind,
    TaskKindType,
    TrunkShower,
)


def verify_cti_grid_types() -> None:
    assert_type(Bath.room_fixture_id, pg.Col[int])
    assert_type(Bath.installed_on, pg.Col[date])
    assert_type(Bath.capacity_liters, pg.Col[int])
    assert_type(TaskKindType.pk, pg.Col[TaskKind])
    assert_type(TaskKindType.code, pg.Col[str])
    assert_type(Task.task_kind_type_id, pg.Col[TaskKind])

    bath = Bath(room_id=1, installed_on=date(2026, 4, 1), capacity_liters=900)
    parent_ref: RoomFixture = bath
    assert_type(parent_ref.room_fixture_id, int)
    assert_type(bath.room_fixture_id, int)
    assert_type(bath.installed_on, date)
    assert_type(bath.capacity_liters, int)

    cleaning = CleaningTask(
        room_id=1,
        summary="Deep scrub",
        extra_towels=4,
        peanut_refill_kg=8,
    )
    task_ref: Task = cleaning
    assert_type(task_ref.task_id, int)
    assert_type(cleaning.task_kind_type_id, TaskKind)
    assert_type(cleaning.room_id, int)
    assert_type(cleaning.extra_towels, int)

    q_bath = pg.select(Bath).where(Bath.capacity_liters >= 500)
    assert_type(q_bath, pgt.Select[Bath])

    q_promote_raw = pg.insert_subtype(TrunkShower, room_fixture_id=1, nozzle_count=6)
    assert_type(q_promote_raw, pgt.InsertSubtype[TrunkShower])
    q_promote = q_promote_raw.returning(TrunkShower)
    assert_type(q_promote, pgt.Returning[TrunkShower])
