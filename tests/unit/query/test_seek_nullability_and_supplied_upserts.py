"""Unit tests for keyset seek uniqueness, outer-join DTO nullability, and supplied-set upserts."""

import copy
import importlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, NewType, cast

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    Guest,
    GuestReview,
    Room,
    Task,
    TaskKindType,
)

_into_targets_mod = importlib.import_module("pgdorm.query._clauses._into_targets")
resolve_field_post = _into_targets_mod.resolve_field_post
wrap_flat_into_target = _into_targets_mod.wrap_flat_into_target

pytestmark = pytest.mark.unit

type _OptInterval = pgd.Interval | None
_Label = NewType("_Label", str)


@dataclass(frozen=True, slots=True)
class _StrictOuterRoomDto:
    guest_id: int
    number: str


@dataclass(frozen=True, slots=True)
class _OptionalOuterRoomDto:
    guest_id: int
    number: str | None


@dataclass(frozen=True, slots=True)
class _OuterExprStrictDto:
    guest_id: int
    label: str


@dataclass(frozen=True, slots=True)
class _OuterCountStrictDto:
    guest_id: int
    cnt: int


@dataclass(frozen=True, slots=True)
class _DynamicAnyDto:
    guest_id: Any
    email: object


def test_seek_after_and_seek_before_enforce_unique_order_by() -> None:
    # Primary key, NOT NULL single UNIQUE, composite UNIQUE, and GROUP BY are accepted.
    pgd.compile(pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_after(10))
    pgd.compile(pgd.select(Guest).order_by(Guest.email.asc()).seek_before("m@savanna.org"))
    pgd.compile(
        pgd.select(Room).order_by(Room.dormitory_id.asc(), Room.number.asc()).seek_after(1, "101")
    )
    pgd.compile(
        pgd.select(Room)
        .columns(Room.floor, pgd.count().alias("cnt"))
        .group_by(Room.floor)
        .order_by(Room.floor.asc())
        .seek_after(1)
    )

    # Non-unique ordering is rejected unless an explicit non-empty reason is given.
    with pytest.raises(pgd.QueryBuildError, match="unique tie-breaker"):
        pgd.select(Guest).order_by(Guest.last_name.asc()).seek_after("Kalahari")
    with pytest.raises(pgd.QueryBuildError, match="unique tie-breaker"):
        pgd.select(Room).order_by(Room.dormitory_id.asc()).seek_before(1)
    with pytest.raises(pgd.QueryBuildError, match="unique tie-breaker"):
        (
            pgd.select(Room)
            .columns(Room.floor, Room.max_guests)
            .group_by(Room.floor, Room.max_guests)
            .order_by(Room.floor.asc())
            .seek_after(1)
        )
    with pytest.raises(pgd.QueryBuildError, match="non-empty reason"):
        pgd.select(Guest).order_by(Guest.last_name.asc()).seek_after(
            "Kalahari", allow_non_unique_reason="   "
        )

    ok_reasoned = pgd.compile(
        pgd.select(Guest)
        .order_by(Guest.last_name.asc())
        .seek_after("Kalahari", allow_non_unique_reason="approximate preview")
    )
    assert "last_name >" in ok_reasoned.sql

    # Non-TableSource root (CTE joined to a table) bypasses base-table PK checks cleanly.
    cte = pgd.cte("g_cte", pgd.select(Guest).columns(Guest.guest_id))
    pgd.compile(
        pgd.with_(
            cte,
            query=pgd.select(cte)
            .join(Guest, on=Guest.guest_id == cte.col("guest_id", int))
            .columns(Guest.guest_id, Guest.last_name)
            .order_by(Guest.last_name.asc())
            .seek_after("Kalahari"),
        )
    )


def test_outer_join_projected_into_nullability_validation() -> None:
    # LEFT JOIN projecting non-optional target column into strict DTO raises QueryBuildError.
    with pytest.raises(pgd.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.dormitory_id.alias("guest_id"), Room.number)
            .into(_StrictOuterRoomDto)
        )

    # Pure SelectedCols path (no ExprBase items in .columns(...)).
    @dataclass(frozen=True, slots=True)
    class _StrictColsOnly:
        dormitory_id: int
        number: str

    with pytest.raises(pgd.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.dormitory_id, Room.number)
            .into(_StrictColsOnly)
        )

    @dataclass(frozen=True, slots=True)
    class _OptionalColsOnly:
        dormitory_id: int
        number: str | None

    pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.dormitory_id, Room.number)
        .into(_OptionalColsOnly)
    )

    # Non-function outer-joined expression (arithmetic) is rejected on non-optional DTO field.
    with pytest.raises(pgd.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.dormitory_id.alias("guest_id"), (Room.floor + 1).alias("cnt"))
            .into(_OuterCountStrictDto)
        )

    # Optional field is accepted.
    pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.dormitory_id.alias("guest_id"), Room.number)
        .into(_OptionalOuterRoomDto)
    )

    # count() and coalesce with non-null constant or non-nullable root column are accepted.
    pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(
            Dormitory.dormitory_id.alias("guest_id"),
            pgd.count(Room.room_id).alias("cnt"),
        )
        .group_by(Dormitory.dormitory_id)
        .into(_OuterCountStrictDto)
    )
    pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(
            Dormitory.dormitory_id.alias("guest_id"),
            pgd.coalesce(Room.number, "none").alias("label"),
        )
        .into(_OuterExprStrictDto)
    )
    pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(
            Dormitory.dormitory_id.alias("guest_id"),
            pgd.coalesce(Room.number, Dormitory.code).alias("label"),
        )
        .into(_OuterExprStrictDto)
    )

    # coalesce whose fallback is a function call or another outer column is rejected.
    with pytest.raises(pgd.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(
                Dormitory.dormitory_id.alias("guest_id"),
                pgd.coalesce(Room.number, pgd.func("lower", Dormitory.code)).alias("label"),
            )
            .into(_OuterExprStrictDto)
        )
    with pytest.raises(pgd.QueryBuildError, match="outer-joined table"):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(
                Dormitory.dormitory_id.alias("guest_id"),
                pgd.coalesce(Room.number, pgd.lit(None)).alias("label"),
            )
            .into(_OuterExprStrictDto)
        )

    # INNER JOIN keeps non-optional target fields valid.
    pgd.compile(
        pgd.select(Dormitory)
        .join(Room)
        .columns(Dormitory.dormitory_id, Room.number)
        .into(_StrictColsOnly)
    )


def test_supplied_set_upsert_on_conflict_do_select_sti_root_limit_and_cte_col() -> None:
    # by_name=True updates only explicitly supplied fields (preserving omitted defaults).
    g1 = Guest(email="a@savanna.org", first_name="A", last_name="One")
    g2 = Guest(email="b@savanna.org", first_name="B", last_name="Two")
    upsert_sql = pgd.compile(
        pgd.insert_many(Guest, [g1, g2]).on_conflict_do_update(Guest.email, by_name=True)
    ).sql
    assert "first_name = EXCLUDED.first_name" in upsert_sql
    assert "peanut_points = EXCLUDED.peanut_points" not in upsert_sql
    by_name_table_sql = pgd.compile(
        pgd.insert_many(Guest, [g1, g2], by_name=True).on_conflict_do_update(
            Guest.email, by_name=True
        )
    ).sql
    assert "first_name = EXCLUDED.first_name" in by_name_table_sql
    assert "peanut_points = EXCLUDED.peanut_points" not in by_name_table_sql

    # Heterogeneous supplied sets on Table instances or mappings fail fast.
    g_extra = Guest(email="c@savanna.org", first_name="C", last_name="Three", phone="+1")
    with pytest.raises(pgd.QueryBuildError, match="heterogeneous supplied sets"):
        pgd.insert_many(Guest, [g1, g_extra]).on_conflict_do_update(Guest.email, by_name=True)

    with pytest.raises(pgd.QueryBuildError, match="heterogeneous keys"):
        pgd.insert_many(
            Guest,
            [
                {"email": "a@savanna.org", "first_name": "A", "last_name": "One"},
                {"email": "b@savanna.org", "first_name": "B", "last_name": "Two", "phone": "1"},
            ],
            by_name=True,
        ).on_conflict_do_update(Guest.email, by_name=True)

    # Homogeneous mappings and dataclass AttrRows pass cleanly.
    pgd.compile(
        pgd.insert_many(
            Guest,
            [
                {"email": "a@savanna.org", "first_name": "A", "last_name": "One"},
                {"email": "b@savanna.org", "first_name": "B", "last_name": "Two"},
            ],
            by_name=True,
        ).on_conflict_do_update(Guest.email, by_name=True)
    )

    @dataclass(frozen=True, slots=True)
    class _GuestInput:
        email: str
        first_name: str
        last_name: str

    pgd.compile(
        pgd.insert_many(
            Guest,
            [_GuestInput("a@savanna.org", "A", "One")],
            by_name=True,
        ).on_conflict_do_update(Guest.email, by_name=True)
    )

    # on_conflict_do_select requires a conflict target and .returning(...).
    with pytest.raises(pgd.QueryBuildError, match="conflict target"):
        pgd.insert(Guest).values(g1).on_conflict_do_select()
    with pytest.raises(pgd.QueryBuildError, match=r"requires a \.returning"):
        pgd.compile(pgd.insert(Guest).values(g1).on_conflict_do_select(Guest.email))

    # Bare STI root INSERT is rejected while concrete variant succeeds.
    bare_root = cast(Any, Task)(task_kind_type_id=TaskKindType.CLEANING, room_id=1, summary="bare")
    with pytest.raises(pgd.QueryBuildError, match="Cannot INSERT STI root"):
        pgd.insert(Task).values(bare_root)
    with pytest.raises(pgd.QueryBuildError, match="Cannot INSERT STI root"):
        pgd.insert_many(Task, [bare_root])
    pgd.compile(pgd.insert(CleaningTask).values(CleaningTask(room_id=1, summary="ok")))

    # limit() and offset() reject > i64::MAX.
    with pytest.raises(ValueError, match="BIGINT max"):
        pgd.select(Guest).limit(2**63)
    with pytest.raises(ValueError, match="BIGINT max"):
        pgd.select(Guest).offset(2**63, reason="overflow check")

    # Cte.col() validation and resolution.
    cte = pgd.cte("rev_cte", pgd.select(GuestReview).columns(GuestReview.guest_review_id))
    cte_sql = pgd.compile(
        pgd.with_(cte, query=pgd.select(cte).columns(cte.col("guest_review_id", int)))
    ).sql
    assert "FROM rev_cte" in cte_sql
    assert "guest_review_id" in cte_sql
    with pytest.raises(pgd.QueryBuildError, match="non-empty column name"):
        cte.col("   ", int)
    with pytest.raises(pgd.QueryBuildError, match="does not project column"):
        cte.col("missing_col", int)


def test_resolve_field_post_handles_aliases_newtypes_intervals_and_any() -> None:
    p_alias = resolve_field_post(None, _OptInterval, label="dto.iv")
    assert p_alias is not None
    assert p_alias[4] == "pg_interval"
    assert p_alias[2] is False

    p_td = resolve_field_post(None, timedelta, label="dto.td")
    assert p_td is not None
    assert p_td[4] == "timedelta"
    assert p_td[2] is True

    p_both = resolve_field_post(None, pgd.Interval | timedelta, label="dto.both")
    assert p_both is not None
    assert p_both[4] is None

    p_nt = resolve_field_post(None, Annotated[_Label, "meta"], label="dto.lbl")
    assert p_nt is not None
    assert p_nt[2] is True

    p_inf = resolve_field_post(None, datetime | pgd.enums.PgInfinity, label="dto.ts")
    assert p_inf is not None
    assert p_inf[3] is False

    p_any = resolve_field_post(None, Any, label="dto.any")
    assert p_any is None

    # Interval column fallback when DTO annotation is neither Interval nor timedelta.
    iv_col = copy.copy(Guest.guest_id)
    iv_col.name = "dur"
    iv_col.pg_type = "interval"
    iv_col.is_pg_interval = True
    p_col_iv = resolve_field_post(iv_col, str, label="dto.dur")
    assert p_col_iv is not None
    assert p_col_iv[4] == "pg_interval"
    iv_col.is_pg_interval = False
    p_col_td = resolve_field_post(iv_col, str, label="dto.dur")
    assert p_col_td is not None
    assert p_col_td[4] == "timedelta"

    # Flat DTO whose fields are all Any/object returns the model unwrapped.
    assert (
        wrap_flat_into_target(
            _DynamicAnyDto, {"guest_id": Guest.guest_id, "email": Guest.first_name}
        )
        is _DynamicAnyDto
    )
    pgd.compile(pgd.select(Guest).columns(Guest.guest_id, Guest.email).into(_DynamicAnyDto))
