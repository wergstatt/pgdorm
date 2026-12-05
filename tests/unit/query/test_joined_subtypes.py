"""Joined-table (CTI) subtypes resolve inherited columns on their ancestors' tables everywhere.

`CleaningTask` keeps `extra_towels` on `cleaning_task`, but `summary` and `room_id` on `task`.
"""

from datetime import UTC, datetime

import pytest

import pgdorm as pg
from tests.test_support.dorm import Bath, CleaningTask, MudBath, Room, Task

pytestmark = pytest.mark.unit


class Ledger(pg.Table, schema="public"):
    ledger_id: pg.Col[int] = pg.pk(default=pg.identity())
    archived: pg.Col[bool] = pg.col(default=False)

    @classmethod
    def __default_filter__(cls) -> pg.Expr[bool] | None:
        return cls.archived == False  # noqa: E712


class LedgerEntry(Ledger, joined=True):
    cents: pg.Col[int]


def test_aliased_subtype_qualifies_inherited_columns_on_an_aliased_parent_join() -> None:
    ct = CleaningTask.alias("ct")
    sql = pg.compile(pg.select(ct).where(ct.summary == "towels")).sql
    assert (
        "FROM housekeeping.cleaning_task AS ct\n"
        "JOIN housekeeping.task AS ct__task ON ct.task_id = ct__task.task_id" in sql
    )
    assert "ct__task.summary," in sql
    assert "ct.extra_towels," in sql
    assert "WHERE ct__task.summary = $1" in sql
    assert " ct.summary" not in sql


def test_two_aliases_of_one_subtype_get_distinct_parent_joins() -> None:
    a, b = CleaningTask.alias("a"), CleaningTask.alias("b")
    sql = pg.compile(
        pg.select(a)
        .join(b, on=a.room_id == b.room_id)
        .where(a.task_id != b.task_id)
        .columns(a.summary, b.summary)
    ).sql
    assert sql == (
        "SELECT a__task.summary, b__task.summary\n"
        "FROM housekeeping.cleaning_task AS a\n"
        "JOIN housekeeping.task AS a__task ON a.task_id = a__task.task_id\n"
        "CROSS JOIN housekeeping.cleaning_task AS b\n"
        "JOIN housekeeping.task AS b__task ON b__task.task_id = b.task_id "
        "AND a__task.room_id = b__task.room_id\n"
        "WHERE a.task_id <> b.task_id"
    )


def test_joining_a_subtype_through_an_inherited_fk_joins_its_parent_first() -> None:
    inner = pg.compile(pg.select(Room).join(CleaningTask)).sql
    assert (
        "FROM housekeeping.room\n"
        "JOIN housekeeping.task ON room.room_id = task.room_id\n"
        "JOIN housekeeping.cleaning_task ON task.task_id = cleaning_task.task_id"
    ) in inner

    ct = CleaningTask.alias("ct")
    outer = pg.compile(pg.select(Room).join(ct, kind=pg.enums.JoinKind.LEFT).columns(ct.summary))
    # Other task kinds must not match the outer join, so the parent join carries the variant.
    assert (
        "LEFT JOIN housekeeping.task AS ct__task ON ct__task.room_id = room.room_id "
        "AND ct__task.task_kind_type_id = $1\n"
        "LEFT JOIN housekeeping.cleaning_task AS ct ON ct__task.task_id = ct.task_id"
    ) in outer.sql


def test_subtype_as_left_table_reaches_its_parents_fks() -> None:
    sql = pg.compile(pg.select(CleaningTask).join(Room)).sql
    assert (
        "FROM housekeeping.cleaning_task\n"
        "JOIN housekeeping.task USING (task_id)\n"
        "JOIN housekeeping.room USING (room_id)" in sql
    )


def test_semi_join_onto_a_subtype_scans_it_with_its_parent() -> None:
    pending = pg.select(Room).semi_join(CleaningTask, where=CleaningTask.summary == "towels")
    assert (
        "  FROM housekeeping.cleaning_task\n"
        "  JOIN housekeeping.task USING (task_id)\n"
        "  WHERE task.room_id = room.room_id AND task.summary = $1"
    ) in pg.compile(pending).sql


@pytest.mark.parametrize("join_name", ["asof_join", "knn_join"])
def test_temporal_joins_onto_a_subtype_scan_it_with_its_parent(join_name: str) -> None:
    newest = getattr(pg.select(Room), join_name)(
        CleaningTask, on_at=(pg.lit(datetime(2026, 6, 1, tzinfo=UTC)), CleaningTask.task_id)
    )
    sql = pg.compile(newest.allow_seq_scan(reason="tiny fixture")).sql
    assert "FROM housekeeping.cleaning_task AS cleaning_task\n" in sql
    assert "JOIN housekeeping.task USING (task_id)\n" in sql
    assert "task.room_id = room.room_id" in sql


def test_temporal_join_lint_requires_eq_and_order_columns_on_one_table() -> None:
    lookup = pg.select(Room).asof_join(CleaningTask, on_at=(pg.lit(3), CleaningTask.extra_towels))
    with pytest.raises(pg.JoinLintError, match="lacks a composite B-tree index"):
        pg.compile(lookup)


def test_update_joins_ancestors_for_inherited_filters_and_returning() -> None:
    sql = pg.compile(
        pg.update(CleaningTask)
        .set(extra_towels=6)
        .where(CleaningTask.summary == "towels")
        .returning(CleaningTask.extra_towels, CleaningTask.summary)
    ).sql
    assert sql == (
        "UPDATE housekeeping.cleaning_task\n"
        "SET extra_towels = $1\n"
        "FROM housekeeping.task\n"
        "WHERE task.task_id = cleaning_task.task_id AND task.summary = $2\n"
        "RETURNING cleaning_task.extra_towels, task.summary"
    )


def test_delete_removes_the_root_row_so_every_level_cascades() -> None:
    sql = pg.compile(
        pg.delete(CleaningTask).where(CleaningTask.extra_towels > 3).returning(CleaningTask.summary)
    ).sql
    assert sql == (
        "DELETE FROM housekeeping.task\n"
        "USING housekeeping.cleaning_task\n"
        "WHERE task.task_id = cleaning_task.task_id AND cleaning_task.extra_towels > $1\n"
        "RETURNING task.summary"
    )


def test_returning_old_new_must_name_the_written_table() -> None:
    stmt = (
        pg.update(CleaningTask)
        .set(extra_towels=6)
        .where(CleaningTask.task_id == 1)
        .returning(pg.old(CleaningTask.summary))
    )
    with pytest.raises(pg.QueryBuildError, match=r"RETURNING OLD\.summary must name a column"):
        pg.compile(stmt)


def test_multi_level_chain_aliases_every_ancestor() -> None:
    spa = MudBath.alias("spa")
    sql = pg.compile(pg.select(spa).where(spa.capacity_liters > 500)).sql
    assert "WHERE spa__bath.capacity_liters > $1" in sql
    assert (
        "JOIN housekeeping.bath AS spa__bath ON spa.room_fixture_id = spa__bath.room_fixture_id"
        in sql
    )
    assert (
        "JOIN housekeeping.room_fixture AS spa__room_fixture "
        "ON spa.room_fixture_id = spa__room_fixture.room_fixture_id"
    ) in sql
    assert "spa__room_fixture.installed_on" in sql
    assert "spa.mud_temp_c" in sql
    delete = pg.compile(pg.delete(MudBath).where(MudBath.capacity_liters > 500)).sql
    assert delete.startswith(
        "DELETE FROM housekeeping.room_fixture\nUSING housekeeping.mud_bath, housekeeping.bath\n"
    )
    assert (
        "bath.room_fixture_id = mud_bath.room_fixture_id "
        "AND room_fixture.room_fixture_id = mud_bath.room_fixture_id"
    ) in delete


def test_joining_from_the_parent_reuses_it_instead_of_joining_it_twice() -> None:
    by_fk = pg.compile(pg.select(Task).join(CleaningTask).allow_seq_scan(reason="tiny")).sql
    assert by_fk.count("JOIN housekeeping.task") == 0
    assert by_fk.endswith(
        "FROM housekeeping.task\nJOIN housekeeping.cleaning_task USING (task_id, task_kind_type_id)"
    )
    by_on = pg.compile(pg.select(Task).join(CleaningTask, on=Task.task_id == CleaningTask.task_id))
    assert "JOIN housekeeping.cleaning_task ON task.task_id = cleaning_task.task_id" in by_on.sql


def test_outer_join_through_an_ancestor_fk_needs_a_discriminator() -> None:
    with pytest.raises(pg.QueryBuildError, match="needs a discriminator on 'RoomFixture'"):
        pg.select(Room).join(Bath, kind=pg.enums.JoinKind.LEFT)


def test_join_on_expression_refuses_subtypes_with_default_filters() -> None:
    a, b = LedgerEntry.alias("a"), LedgerEntry.alias("b")
    with pytest.raises(pg.QueryBuildError, match="default_filter is not supported"):
        pg.select(a).join(b, on=a.cents == b.cents)


def test_temporal_join_onto_a_subtype_needs_an_alias_when_its_parent_is_joined() -> None:
    with pytest.raises(pg.QueryBuildError, match="'task' is already part of this query"):
        pg.select(Room).join(Task).asof_join(
            CleaningTask, on_at=(pg.lit(3), CleaningTask.task_id), via=CleaningTask.room_id
        )


def test_returning_old_new_of_the_written_table_stays_unqualified() -> None:
    sql = pg.compile(
        pg.update(CleaningTask)
        .set(extra_towels=6)
        .where(CleaningTask.task_id == 1)
        .returning(pg.old(CleaningTask.extra_towels))
    ).sql
    assert sql.endswith("RETURNING OLD.extra_towels")
