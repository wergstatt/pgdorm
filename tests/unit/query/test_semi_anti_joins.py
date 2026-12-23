import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    Booking,
    Dormitory,
    Guest,
    GuestReviewArchive,
    RatePlan,
    Region,
    Room,
    StayQuote,
    Task,
)


@pytest.mark.unit
def test_semi_and_anti_join_compile_to_indented_exists() -> None:
    rooms_with_open_chores = pg.compile(
        pg.select(Room).columns(Room.room_id).semi_join(Task, where=Task.done.is_false())
    )
    assert rooms_with_open_chores.sql == (
        "SELECT room_id\n"
        "FROM ops.room\n"
        "WHERE EXISTS (\n"
        "  SELECT 1\n"
        "  FROM ops.task\n"
        "  WHERE task.room_id = room.room_id AND task.done IS FALSE\n"
        ")"
    )

    guests_never_booked = pg.compile(
        pg.select(Guest).columns(Guest.guest_id, Guest.email).anti_join(Booking)
    )
    assert guests_never_booked.sql == (
        "SELECT guest_id, email\n"
        "FROM desk.guest\n"
        "WHERE NOT EXISTS (\n"
        "  SELECT 1\n"
        "  FROM desk.booking\n"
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
            query=pg.select(room_cte)
            .columns(room_cte[Room.room_id])
            .semi_join(Task, on=Task.room_id == room_cte[Room.room_id]),
        )
    )
    assert "EXISTS (\n    SELECT 1\n    FROM ops.task" in q_cte.sql or (
        "WHERE EXISTS (\n  SELECT 1\n  FROM ops.task" in q_cte.sql
    )

    # Multi-hop join + join_cte + semi_join
    q_hop = pg.compile(
        pg.select(Dormitory)
        .join(Room)
        .join_cte(room_cte, Room.room_id, room_cte[Room.room_id])
        .semi_join(Task)
    )
    assert "task.room_id = room.room_id" in q_hop.sql

    # Composite FK correlation: a stay quote matches its rate plan on (dormitory_id, rate_plan_id)
    q_comp = pg.compile(pg.select(RatePlan).semi_join(StayQuote))
    assert (
        "stay_quote.dormitory_id = rate_plan.dormitory_id "
        "AND stay_quote.rate_plan_id = rate_plan.rate_plan_id"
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
    # GuestReviewArchive intentionally omits the FK index on guest_id.
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Guest).semi_join(GuestReviewArchive))

    q_ok = pg.compile(
        pg.select(Guest)
        .semi_join(GuestReviewArchive)
        .anti_join(Booking)
        .allow_seq_scan(reason="cold archive audit")
    )
    assert "EXISTS (\n  SELECT 1\n  FROM desk.guest_review_archive" in q_ok.sql
    assert "NOT EXISTS (\n  SELECT 1\n  FROM desk.booking" in q_ok.sql


@pytest.mark.unit
def test_every_join_compiles_null_safe_universal_quantifier() -> None:
    q = pg.compile(
        pg.select(Room)
        .columns(Room.room_id)
        .every_join(Task, where=Task.claimed_by.contains("Bram"))
    )
    assert q.sql == (
        "SELECT room_id\n"
        "FROM ops.room\n"
        "WHERE NOT EXISTS (\n"
        "  SELECT 1\n"
        "  FROM ops.task\n"
        "  WHERE task.room_id = room.room_id AND task.claimed_by LIKE $1 ESCAPE $2 IS NOT TRUE\n"
        ")"
    )

    q_compound = pg.compile(
        pg.select(Room)
        .columns(Room.room_id)
        .every_join(Task, where=(Task.claimed_by == "Bram") & Task.done.is_true())
    )
    assert "(task.claimed_by = $1 AND task.done IS TRUE) IS NOT TRUE" in q_compound.sql

    q_non_empty = pg.compile(
        pg.select(Room)
        .columns(Room.room_id)
        .every_join(Task, where=Task.done.is_true(), require_non_empty=True)
    )
    assert "NOT EXISTS (\n  SELECT 1\n  FROM ops.task\n" in q_non_empty.sql
    assert "AND EXISTS (\n  SELECT 1\n  FROM ops.task\n  WHERE task.room_id = room.room_id\n)" in (
        q_non_empty.sql
    )

    with pytest.raises(pg.QueryBuildError, match="requires a non-None where="):
        pg.select(Room).every_join(Task, where=None)  # ty: ignore[invalid-argument-type]

    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(
            pg.select(Guest).every_join(GuestReviewArchive, where=GuestReviewArchive.title == "ok")
        )
