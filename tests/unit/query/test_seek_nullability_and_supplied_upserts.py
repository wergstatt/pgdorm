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

type _OptInterval = pgd.types.Interval | None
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
        .columns(Room.floor, pgd.fn.count().alias("cnt"))
        .group_by(Room.floor)
        .order_by(Room.floor.asc())
        .seek_after(1)
    )

    # Non-unique ordering is rejected unless an explicit non-empty reason is given.
    with pytest.raises(pgd.errors.QueryBuildError, match="unique tie-breaker"):
        pgd.select(Guest).order_by(Guest.last_name.asc()).seek_after("Kalahari")
    with pytest.raises(pgd.errors.QueryBuildError, match="unique tie-breaker"):
        pgd.select(Room).order_by(Room.dormitory_id.asc()).seek_before(1)
    with pytest.raises(pgd.errors.QueryBuildError, match="unique tie-breaker"):
        (
            pgd.select(Room)
            .columns(Room.floor, Room.max_guests)
            .group_by(Room.floor, Room.max_guests)
            .order_by(Room.floor.asc())
            .seek_after(1)
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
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
    @dataclass(frozen=True, slots=True)
    class _StrictColsOnly:
        dormitory_id: int
        number: str

    @dataclass(frozen=True, slots=True)
    class _OptionalColsOnly:
        dormitory_id: int
        number: str | None

    base_lj = pgd.select(Dormitory).left_join(Room)
    d_gid = Dormitory.dormitory_id.alias("guest_id")
    for cols, dto in (
        ((d_gid, Room.number), _StrictOuterRoomDto),
        ((Dormitory.dormitory_id, Room.number), _StrictColsOnly),
        ((d_gid, (Room.floor + 1).alias("cnt")), _OuterCountStrictDto),
        (
            (d_gid, pgd.fn.coalesce(Room.number, pgd.func("lower", Dormitory.code)).alias("label")),
            _OuterExprStrictDto,
        ),
        ((d_gid, pgd.fn.coalesce(Room.number, pgd.lit(None)).alias("label")), _OuterExprStrictDto),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match="outer-joined table"):
            base_lj.columns(*cols).into(dto)

    pgd.compile(base_lj.columns(Dormitory.dormitory_id, Room.number).into(_OptionalColsOnly))
    pgd.compile(base_lj.columns(d_gid, Room.number).into(_OptionalOuterRoomDto))
    pgd.compile(
        base_lj.columns(d_gid, pgd.fn.count(Room.room_id).alias("cnt"))
        .group_by(Dormitory.dormitory_id)
        .into(_OuterCountStrictDto)
    )
    for fb in ("none", Dormitory.code):
        pgd.compile(
            base_lj.columns(d_gid, pgd.fn.coalesce(Room.number, fb).alias("label")).into(
                _OuterExprStrictDto
            )
        )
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
        pgd.insert(Guest).values([g1, g2]).on_conflict_do_update(Guest.email, by_name=True)
    ).sql
    assert "first_name = EXCLUDED.first_name" in upsert_sql
    assert "peanut_points = EXCLUDED.peanut_points" not in upsert_sql
    by_name_table_sql = pgd.compile(
        pgd.insert(Guest)
        .values([g1, g2], by_name=True)
        .on_conflict_do_update(Guest.email, by_name=True)
    ).sql
    assert "first_name = EXCLUDED.first_name" in by_name_table_sql
    assert "peanut_points = EXCLUDED.peanut_points" not in by_name_table_sql

    # Heterogeneous supplied sets on Table instances or mappings fail fast.
    g_extra = Guest(email="c@savanna.org", first_name="C", last_name="Three", phone="+1")
    r1 = {"email": "a@savanna.org", "first_name": "A", "last_name": "One"}
    r2 = {"email": "b@savanna.org", "first_name": "B", "last_name": "Two"}
    with pytest.raises(pgd.errors.QueryBuildError, match="heterogeneous supplied sets"):
        pgd.insert(Guest).values([g1, g_extra]).on_conflict_do_update(Guest.email, by_name=True)
    with pytest.raises(pgd.errors.QueryBuildError, match="heterogeneous keys"):
        pgd.insert(Guest).values([r1, {**r2, "phone": "1"}], by_name=True).on_conflict_do_update(
            Guest.email, by_name=True
        )

    # Homogeneous mappings and dataclass AttrRows pass cleanly.
    pgd.compile(
        pgd.insert(Guest)
        .values([r1, r2], by_name=True)
        .on_conflict_do_update(Guest.email, by_name=True)
    )

    @dataclass(frozen=True, slots=True)
    class _GuestInput:
        email: str
        first_name: str
        last_name: str

    pgd.compile(
        pgd.insert(Guest)
        .values([_GuestInput("a@savanna.org", "A", "One")], by_name=True)
        .on_conflict_do_update(Guest.email, by_name=True)
    )

    bare = cast(Any, Task)(task_kind_type_id=TaskKindType.CLEANING, room_id=1, summary="bare")
    cte = pgd.cte("rev_cte", pgd.select(GuestReview).columns(GuestReview.guest_review_id))
    for exc, match, fn in (
        (
            pgd.errors.QueryBuildError,
            "conflict target",
            lambda: pgd.insert(Guest).values(g1).on_conflict_do_select(),
        ),
        (
            pgd.errors.QueryBuildError,
            r"requires a \.returning",
            lambda: pgd.compile(pgd.insert(Guest).values(g1).on_conflict_do_select(Guest.email)),
        ),
        (
            pgd.errors.QueryBuildError,
            "Cannot INSERT STI root",
            lambda: pgd.insert(Task).values(bare),
        ),
        (
            pgd.errors.QueryBuildError,
            "Cannot INSERT STI root",
            lambda: pgd.insert(Task).values([bare]),
        ),
        (ValueError, "BIGINT max", lambda: pgd.select(Guest).limit(2**63)),
        (
            ValueError,
            "BIGINT max",
            lambda: pgd.select(Guest).offset(2**63, reason="overflow check"),
        ),
        (pgd.errors.QueryBuildError, "non-empty column name", lambda: cte.col("   ", int)),
        (
            pgd.errors.QueryBuildError,
            "does not project column",
            lambda: cte.col("missing_col", int),
        ),
    ):
        with pytest.raises(exc, match=match):
            fn()
    pgd.compile(pgd.insert(CleaningTask).values(CleaningTask(room_id=1, summary="ok")))
    cte_sql = pgd.compile(
        pgd.with_(cte, query=pgd.select(cte).columns(cte.col("guest_review_id", int)))
    ).sql
    assert "FROM rev_cte" in cte_sql
    assert "guest_review_id" in cte_sql


def test_resolve_field_post_handles_aliases_newtypes_intervals_and_any() -> None:
    for val, checks in (
        (_OptInterval, ((4, "pg_interval"), (2, False))),
        (timedelta, ((4, "timedelta"), (2, True))),
        (pgd.types.Interval | timedelta, ((4, None),)),
        (Annotated[_Label, "meta"], ((2, True),)),
        (datetime | pgd.enums.PgInfinity, ((3, False),)),
    ):
        post = resolve_field_post(None, val, label="dto.f")
        assert post is not None
        for idx, exp in checks:
            assert post[idx] == exp
    assert resolve_field_post(None, Any, label="dto.any") is None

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


def test_lower_seek_predicate_pure_expr_nodes_without_sql_writer() -> None:
    from pgdorm.model import (
        BoolCombineNode,
        CompareNode,
        IsNullNode,
        LitNode,
        ParamNode,
        TupleNode,
        UntypedParamRef,
    )

    lower_seek = importlib.import_module(
        "pgdorm.query._compile._compile_select"
    ).lower_seek_predicate

    # 1. Single non-null column (ASC/DESC, seek_after/seek_before, ParamRef, UntypedParamRef, Expr)
    single_after = lower_seek((Guest.guest_id.asc(),), (42,), before=False)
    assert single_after == CompareNode(
        op=">", left=Guest.guest_id.to_expr_node(), right=LitNode(value=42, pg_type="int8")
    )
    single_before = lower_seek((Guest.guest_id.desc(),), (pgd.param("cur", int),), before=True)
    assert isinstance(single_before, CompareNode)
    assert single_before.op == ">"
    assert isinstance(single_before.right, ParamNode)
    assert single_before.right.name == "cur"
    untyped = lower_seek((Guest.guest_id.asc(),), (UntypedParamRef(name="u"),), before=True)
    assert isinstance(untyped, CompareNode)
    assert untyped.op == "<"
    assert untyped.right == ParamNode(name="u", pg_type="int8")
    expr_val = lower_seek((Guest.guest_id.asc(),), (pgd.lit(7),), before=False)
    assert isinstance(expr_val, CompareNode)
    assert expr_val.right == pgd.lit(7).node

    # 2. Homogeneous multi-column tuple comparison
    hom = lower_seek((Guest.last_name.asc(), Guest.guest_id.asc()), ("Kalahari", 9), before=False)
    assert isinstance(hom, CompareNode)
    assert hom.op == ">"
    assert isinstance(hom.left, TupleNode)
    assert isinstance(hom.right, TupleNode)
    assert len(hom.left.items) == 2

    # 3. Mixed ASC/DESC trichotomy lowers to BoolCombineNode(AND / OR)
    mixed = lower_seek(
        (Guest.last_name.desc(), Guest.guest_id.asc()), ("Kalahari", 9), before=False
    )
    assert isinstance(mixed, BoolCombineNode)
    assert mixed.op == "AND"
    assert isinstance(mixed.items[0], CompareNode)
    assert mixed.items[0].op == "<="
    assert isinstance(mixed.items[1], BoolCombineNode)
    assert mixed.items[1].op == "OR"

    # 4. Nullable NULLS FIRST / NULLS LAST + None cursor + outer-join nullification
    nl_val = lower_seek(
        (Guest.country.asc(nulls_last=True), Guest.guest_id.asc()),
        ("PT", 3),
        before=False,
    )
    assert isinstance(nl_val, BoolCombineNode)
    assert nl_val.op == "AND"
    assert isinstance(nl_val.items[1], BoolCombineNode)
    assert any(isinstance(it, IsNullNode) for it in nl_val.items[1].items)

    nf_none = lower_seek((Guest.country.asc(nulls_first=True),), (None,), before=False)
    assert nf_none == IsNullNode(expr=Guest.country.to_expr_node(), negated=True)

    lj_none = lower_seek(
        (Room.floor.asc(nulls_last=True), Dormitory.dormitory_id.asc()),
        (None, 2),
        before=False,
        nullified=frozenset({"room"}),
    )
    assert isinstance(lj_none, BoolCombineNode)
    assert lj_none.op == "AND"
    assert lj_none.items[0] == IsNullNode(expr=Room.floor.to_expr_node(), negated=False)
