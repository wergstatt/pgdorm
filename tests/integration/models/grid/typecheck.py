from datetime import date
from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import BoundCol
from tests.test_support.dorm import (
    Bath,
    CleaningTask,
    RoomFixture,
    Task,
    TaskKind,
    TaskKindType,
    TrunkShower,
)


def verify_composition_and_sti_types() -> None:
    assert_type(RoomFixture.installed_on, BoundCol[RoomFixture, date])
    assert_type(Bath.bath_id, BoundCol[Bath, int])
    assert_type(Bath.room_fixture_id, BoundCol[Bath, int])
    assert_type(Bath.capacity_liters, BoundCol[Bath, pgd.types.Int4])
    assert_type(TaskKindType.pk, pgd.Col[TaskKind])
    assert_type(TaskKindType.code, pgd.Col[str])
    assert_type(Task.task_kind_type_id, BoundCol[Task, TaskKind])

    fixture = RoomFixture(room_id=1, installed_on=date(2026, 4, 1))
    assert_type(fixture.room_fixture_id, int)
    assert_type(fixture.installed_on, date)

    bath = Bath(room_fixture_id=1, capacity_liters=900)
    assert_type(bath.bath_id, int)
    assert_type(bath.room_fixture_id, int)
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

    q_bath = pgd.select(Bath).where(Bath.capacity_liters >= 500)
    assert_type(q_bath, pgt.Select[Bath])

    q_shower = (
        pgd.insert(TrunkShower)
        .values(TrunkShower(room_fixture_id=1, nozzle_count=6))
        .returning(TrunkShower)
    )
    assert_type(q_shower, pgt.Returning[TrunkShower])
