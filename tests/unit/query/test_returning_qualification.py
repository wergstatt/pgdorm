"""Unit tests for qualified whole-table RETURNING in multi-source UPDATE/DELETE."""

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Dormitory, FrontDeskNote, Guest, Room, Task

pytestmark = pytest.mark.unit


def test_update_from_table_and_cte_qualifies_returning_whole_table() -> None:
    upd_tbl = (
        pgd.update(FrontDeskNote)
        .set(message="updated")
        .from_(Room)
        .where(FrontDeskNote.room_id == Room.room_id)
        .returning(FrontDeskNote)
    )
    sql_tbl = pgd.compile(upd_tbl).sql
    assert "RETURNING front_desk_note.front_desk_note_id" in sql_tbl
    assert "front_desk_note.xmin" in sql_tbl

    # Returning the FROM source table qualifies with its alias too
    room_alias = Room.alias("r_src")
    upd_other = (
        pgd.update(FrontDeskNote)
        .set(message="updated")
        .from_(room_alias)
        .where(FrontDeskNote.room_id == room_alias.room_id)
        .returning(room_alias)
    )
    sql_other = pgd.compile(upd_other).sql
    assert "RETURNING r_src.room_id" in sql_other
    assert "r_src.dormitory_id" in sql_other

    # UPDATE ... FROM CTE (e.g. job-queue claim) qualifies RETURNING target columns
    claimed = pgd.cte(
        "claimed",
        pgd.select(Task)
        .columns(Task.task_id)
        .where(Task.done.is_false())
        .order_by(Task.task_id)
        .limit(1)
        .for_update(skip_locked=True),
    )
    upd_cte = pgd.with_(
        claimed,
        query=pgd.update(Task)
        .set(done=True)
        .from_(claimed)
        .where(Task.task_id == claimed[Task.task_id])
        .returning(Task),
    )
    sql_cte = pgd.compile(upd_cte).sql
    assert "RETURNING task.task_id" in sql_cte
    assert "task.done" in sql_cte


def test_delete_using_table_and_cte_qualifies_returning_whole_table() -> None:
    del_tbl = (
        pgd.delete(FrontDeskNote)
        .using(Dormitory)
        .where(FrontDeskNote.dormitory_id == Dormitory.dormitory_id)
        .returning(FrontDeskNote)
    )
    sql_del = pgd.compile(del_tbl).sql
    assert "RETURNING front_desk_note.front_desk_note_id" in sql_del
    assert "front_desk_note.xmin" in sql_del

    stale = pgd.cte(
        "stale",
        pgd.select(Guest).columns(Guest.guest_id).where(Guest.peanut_points == 0),
    )
    del_cte = pgd.with_(
        stale,
        query=pgd.delete(Guest)
        .using(stale)
        .where(Guest.guest_id == stale[Guest.guest_id])
        .returning(Guest),
    )
    sql_del_cte = pgd.compile(del_cte).sql
    assert "RETURNING guest.guest_id" in sql_del_cte


def test_single_source_returning_remains_unqualified() -> None:
    upd_single = pgd.update(Task).set(done=True).where(Task.task_id == 1).returning(Task)
    sql_single = pgd.compile(upd_single).sql
    assert "RETURNING task_id," in sql_single
    assert "RETURNING task.task_id" not in sql_single
