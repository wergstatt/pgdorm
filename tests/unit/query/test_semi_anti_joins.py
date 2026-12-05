import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    Booking,
    CleaningTask,
    Dormitory,
    Guest,
    Region,
    Room,
    Task,
)


@pytest.mark.unit
def test_semi_and_anti_join_compile_to_indented_exists() -> None:
    rooms_with_open_chores = pg.compile(
        pg.select(Room).columns(Room.room_id).semi_join(Task, where=Task.done.is_false())
    )
    assert rooms_with_open_chores.sql == (
        "SELECT room_id\n"
        "FROM housekeeping.room\n"
        "WHERE EXISTS (\n"
        "  SELECT 1\n"
        "  FROM housekeeping.task\n"
        "  WHERE task.room_id = room.room_id AND task.done IS FALSE\n"
        ")"
    )

    guests_never_booked = pg.compile(
        pg.select(Guest).columns(Guest.guest_id, Guest.email).anti_join(Booking)
    )
    assert guests_never_booked.sql == (
        "SELECT guest_id, email\n"
        "FROM front_desk.guest\n"
        "WHERE NOT EXISTS (\n"
        "  SELECT 1\n"
        "  FROM front_desk.booking\n"
        "  WHERE booking.primary_guest_id = guest.guest_id\n"
        ")"
    )


@pytest.mark.unit
def test_semi_join_reverse_direction_via_on_multihop_composite_and_alias() -> None:
    # Child -> parent direction
    q_rev = pg.compile(pg.select(Task).semi_join(Room, where=Room.number == "101"))
    assert "WHERE room.room_id = task.room_id AND room.number = $1" in q_rev.sql

    # Disambiguation with via=
    q_via = pg.compile(pg.select(Guest).semi_join(Booking, via=Booking.primary_guest_id))
    assert "booking.primary_guest_id = guest.guest_id" in q_via.sql

    # Custom predicate with on= and CTE-rooted Select
    room_cte = pg.cte("room_cte", pg.select(Room).columns(Room.room_id))
    q_cte = pg.compile(
        pg.with_(
            room_cte,
            query=pg.select(room_cte).semi_join(
                Task, on=Task.room_id == room_cte.col("room_id", int)
            ),
        )
    )
    assert "EXISTS (\n    SELECT 1\n    FROM housekeeping.task" in q_cte.sql or (
        "WHERE EXISTS (\n  SELECT 1\n  FROM housekeeping.task" in q_cte.sql
    )

    # Multi-hop join + join_cte + semi_join
    q_hop = pg.compile(
        pg.select(Dormitory)
        .join(Room)
        .join_cte(room_cte, Room.room_id, room_cte.col("room_id", int))
        .semi_join(Task)
    )
    assert "task.room_id = room.room_id" in q_hop.sql

    # Composite FK correlation: a cleaning task matches its task on (task_id, task_kind_type_id)
    q_comp = pg.compile(
        pg.select(Task).semi_join(CleaningTask).allow_seq_scan(reason="tiny chore table")
    )
    assert (
        "cleaning_task.task_id = task.task_id "
        "AND cleaning_task.task_kind_type_id = task.task_kind_type_id"
    ) in q_comp.sql

    # CTE target is rejected with TypeError
    with pytest.raises(TypeError, match="only joins schema Tables"):
        pg.select(Room).semi_join(room_cte)  # ty: ignore[invalid-argument-type]

    # Self semi-join requires alias
    with pytest.raises(pg.QueryBuildError, match=r"requires Table\.alias"):
        pg.select(Region).semi_join(Region)

    child = Region.alias("child")
    q_self = pg.compile(pg.select(Region).anti_join(child, via=child.parent_region_id))
    assert (
        "FROM core.region AS child\n  WHERE child.parent_region_id = region.region_id" in q_self.sql
    )


@pytest.mark.unit
def test_semi_join_enforces_fk_index_lint_and_chaining() -> None:
    # cleaning_task's composite FK to task is only covered by its single-column primary key.
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Task).semi_join(CleaningTask))

    q_ok = pg.compile(
        pg.select(Task)
        .semi_join(CleaningTask)
        .anti_join(Room, where=Room.out_of_service.is_true())
        .allow_seq_scan(reason="tiny chore table")
    )
    assert "EXISTS (\n  SELECT 1\n  FROM housekeeping.cleaning_task" in q_ok.sql
    assert "NOT EXISTS (\n  SELECT 1\n  FROM housekeeping.room" in q_ok.sql
