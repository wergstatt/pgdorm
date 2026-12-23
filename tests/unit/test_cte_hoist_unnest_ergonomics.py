import pytest

import pgdorm as pg
from pgdorm.model import QueryBuildError
from pgdorm.typing import ReadQuery, UnnestSource
from tests.test_support.dorm import Dormitory, Guest, Room, RoomCategory

pytestmark = pytest.mark.unit


def test_auto_hoist_read_cte_select_and_join() -> None:
    heavy = pg.cte("heavy", pg.select(Room).where(Room.max_weight_kg > 3000))
    q = pg.compile(pg.select(heavy).columns(heavy[Room.room_id], heavy[Room.number]))
    assert q.sql.startswith("WITH heavy AS (")
    assert "FROM heavy" in q.sql

    joined = pg.compile(
        pg.select(Dormitory)
        .join_cte(heavy, Dormitory.dormitory_id, heavy[Room.dormitory_id])
        .columns(Dormitory.dormitory_id, heavy[Room.number])
    )
    assert joined.sql.startswith("WITH heavy AS (")
    assert "JOIN heavy ON" in joined.sql


def test_auto_hoist_read_cte_topological_diamond_and_dedup() -> None:
    base = pg.cte("base", pg.select(Room).where(Room.max_weight_kg > 1000))
    left = pg.cte("left_c", pg.select(base).columns(base[Room.room_id]))
    right = pg.cte("right_c", pg.select(base).columns(base[Room.room_id]))
    q = pg.compile(
        pg.select(left)
        .join_cte(right, left[Room.room_id], right[Room.room_id])
        .columns(left[Room.room_id])
    )
    assert q.sql.count("base AS (") == 1
    assert q.sql.index("base AS (") < q.sql.index("left_c AS (")
    assert q.sql.index("base AS (") < q.sql.index("right_c AS (")


def test_auto_hoist_read_cte_duplicate_name_raises() -> None:
    dup1 = pg.cte("dup", pg.select(Room).columns(Room.room_id))
    dup2 = pg.cte("dup", pg.select(Dormitory).columns(Dormitory.dormitory_id))
    left = pg.cte("left_c", pg.select(dup1).columns(dup1[Room.room_id]))
    right = pg.cte("right_c", pg.select(dup2).columns(dup2[Dormitory.dormitory_id]))
    with pytest.raises(QueryBuildError, match="Duplicate CTE name"):
        pg.compile(
            pg.select(left)
            .join_cte(right, left[Room.room_id], right[Dormitory.dormitory_id])
            .columns(left[Room.room_id])
        )


def test_auto_hoist_read_cte_update_delete_and_insert_from_select() -> None:
    targets = pg.cte("targets", pg.select(Room).where(Room.max_weight_kg > 4000))

    upd = pg.compile(
        pg.update(Room)
        .from_(targets)
        .set(max_weight_kg=3999)
        .where(Room.room_id == targets[Room.room_id])
    )
    assert upd.sql.startswith("WITH targets AS (")
    assert "UPDATE ops.room" in upd.sql
    assert "FROM targets" in upd.sql

    dele = pg.compile(pg.delete(Room).using(targets).where(Room.room_id == targets[Room.room_id]))
    assert dele.sql.startswith("WITH targets AS (")
    assert "DELETE FROM ops.room" in dele.sql
    assert "USING targets" in dele.sql

    ins = pg.compile(
        pg.insert(Room).from_select(
            pg.select(targets).columns(targets[Room.dormitory_id], targets[Room.number]),
            columns=[Room.dormitory_id, Room.number],
        )
    )
    assert "INSERT INTO ops.room" in ins.sql
    assert "WITH targets AS (" in ins.sql


def test_unbound_write_cte_raises_and_bound_succeeds() -> None:
    wcte = pg.cte(
        "deleted_r",
        pg.delete(Room).where(Room.max_weight_kg < 100).returning(Room.room_id),
    )
    with pytest.raises(QueryBuildError, match="Writable CTE 'deleted_r'"):
        pg.compile(pg.select(wcte).columns(wcte[Room.room_id]))

    with pytest.raises(QueryBuildError, match="Writable CTE 'deleted_r'"):
        pg.compile(
            pg.update(Room)
            .from_(wcte)
            .set(max_weight_kg=0)
            .where(Room.room_id == wcte[Room.room_id])
        )

    with pytest.raises(QueryBuildError, match="Writable CTE 'deleted_r'"):
        pg.compile(pg.delete(Room).using(wcte).where(Room.room_id == wcte[Room.room_id]))

    bound = pg.compile(pg.with_(wcte, query=pg.select(wcte).columns(wcte[Room.room_id])))
    assert bound.sql.startswith("WITH deleted_r AS (")


def test_unnest_from_join_read_query_and_constant_shape() -> None:
    u1 = pg.unnest(id=[1, 2], label=["a", "b"])
    u2 = pg.unnest(id=[10, 20, 30, 40], label=["x", "y", "z", "w"])
    assert isinstance(u1, UnnestSource)

    sel1 = pg.select(u1).columns(u1.col("id", int), u1.label, u1.ord)
    sel2 = pg.select(u2).columns(u2.col("id", int), u2.label, u2.ord)
    assert isinstance(sel1, ReadQuery)

    c1 = pg.compile(sel1)
    c2 = pg.compile(sel2)
    assert c1.sql == c2.sql
    assert c1.shape_hash == c2.shape_hash
    assert "FROM unnest($1, $2) WITH ORDINALITY AS u(id, label, ord)" in c1.sql

    aliased = u1.as_("batch")
    joined = pg.compile(
        pg.select(Room)
        .left_join(aliased, on=Room.room_id == aliased.col("id", int))
        .columns(Room.number, aliased.col("label", str), aliased.ord)
    )
    assert "LEFT JOIN unnest($1, $2) WITH ORDINALITY AS batch(id, label, ord) ON" in joined.sql


def test_unnest_validation_errors() -> None:
    with pytest.raises(QueryBuildError, match="at least one column"):
        pg.unnest()
    with pytest.raises(QueryBuildError, match="expects a sequence"):
        pg.unnest(name="abc")
    with pytest.raises(QueryBuildError, match="has length 1, expected 2"):
        pg.unnest(id=[1, 2], name=["a"])
    u = pg.unnest(id=[1])
    with pytest.raises(QueryBuildError, match="Unknown column"):
        u.col("missing", int)
    with pytest.raises(QueryBuildError, match="non-empty alias"):
        u.as_("   ")
    with pytest.raises(QueryBuildError, match="requires on="):
        pg.select(Room).join(u)


def test_left_join_order_by_bare_col_and_offset() -> None:
    q = pg.compile(
        pg.select(Room)
        .left_join(Dormitory)
        .order_by(Room.number, Room.max_weight_kg.desc())
        .limit(10)
        .offset(20, reason="admin page 3")
    )
    assert "LEFT JOIN core.dormitory USING (dormitory_id)" in q.sql
    assert "ORDER BY room.number ASC, room.max_weight_kg DESC" in q.sql
    assert "\nLIMIT $1\nOFFSET $2" in q.sql

    q_plain_offset = pg.compile(pg.select(Room).order_by(Room.room_id).limit(10).offset(20))
    assert "\nLIMIT $1\nOFFSET $2" in q_plain_offset.sql

    with pytest.raises(QueryBuildError, match="non-negative integer"):
        pg.select(Room).offset(-1, reason="bad")
    with pytest.raises(QueryBuildError, match="non-negative integer"):
        pg.select(Room).offset(True, reason="bad")
    with pytest.raises(QueryBuildError, match="non-empty reason"):
        pg.select(Room).offset(5, reason="   ")


def test_returning_scalar_exprs_across_dml() -> None:
    room = Room(
        dormitory_id=1,
        number="101",
        floor=1,
        room_category_type_id=RoomCategory.BUNK,
        max_weight_kg=5000,
        max_guests=2,
    )
    ins = pg.compile(
        pg.insert(Room)
        .values(room)
        .returning(Room.room_id, (Room.max_weight_kg + 1).alias("next_cap"))
    )
    assert "AS next_cap" in ins.sql
    assert "RETURNING room_id, max_weight_kg + $9 AS next_cap" in ins.sql

    ins_many = pg.compile(
        pg.insert_many(Room, [room]).returning(Room.room_id, pg.lit("ok").alias("status"))
    )
    assert "AS status" in ins_many.sql

    upd = pg.compile(
        pg.update(Room)
        .set(max_weight_kg=5500)
        .where(Room.room_id == 1)
        .returning(Room.room_id, (Room.max_weight_kg * 2).alias("doubled"))
    )
    assert "RETURNING room_id, max_weight_kg * $3 AS doubled" in upd.sql

    dele = pg.compile(
        pg.delete(Room)
        .where(Room.room_id == 1)
        .returning(Room.room_id, pg.func("upper", Room.number).alias("upper_num"))
    )
    assert "RETURNING room_id, upper(number) AS upper_num" in dele.sql

    mrg = pg.compile(
        pg.merge(Room)
        .using_rows([room])
        .on(Room.number)
        .when_matched_update(max_weight_kg=Room.max_weight_kg)
        .returning(pg.merge_action(), (Room.max_weight_kg + 1).alias("cap_plus"))
    )
    assert "RETURNING merge_action(), t.max_weight_kg + $" in mrg.sql
    assert "AS cap_plus" in mrg.sql


def test_select_col_and_invalid_on_conflict_target_raise_query_build_error() -> None:
    with pytest.raises(QueryBuildError, match="expects a Table, Cte, or UnnestSource"):
        pg.select(Guest.email)  # ty: ignore[no-matching-overload]

    with pytest.raises(QueryBuildError, match="must be a Table column"):
        pg.insert(Room).on_conflict_do_update("number", max_weight_kg=1)  # ty: ignore[invalid-argument-type]

    with pytest.raises(QueryBuildError, match="does not belong to Room"):
        pg.insert(Room).on_conflict_do_update(Guest.email, max_weight_kg=1)

    with pytest.raises(QueryBuildError, match="Duplicate conflict target"):
        pg.insert(Room).on_conflict_do_update(Room.number, Room.number, max_weight_kg=1)

    with pytest.raises(QueryBuildError, match="expects a Table, Cte, or UnnestSource"):
        pg.select(123)  # ty: ignore[no-matching-overload]

    u = pg.unnest(x=[None, None])
    with pytest.raises(AttributeError):
        _ = u.missing
    with pytest.raises(QueryBuildError, match="does not support via= or require_using="):
        pg.select(Guest).join(u, via=Guest.guest_id)

    shared = pg.cte("shared_r", pg.select(Room).columns(Room.room_id))
    c1 = pg.cte("c1", pg.select(shared).columns(shared[Room.room_id]))
    c2 = pg.cte("c2", pg.select(shared).columns(shared[Room.room_id]))
    dedup = pg.compile(
        pg.with_(
            c1,
            c2,
            query=pg.select(c1)
            .columns(c1[Room.room_id])
            .join_cte(c2, c1[Room.room_id], c2[Room.room_id]),
        )
    )
    assert dedup.sql.count("shared_r AS (") == 1
