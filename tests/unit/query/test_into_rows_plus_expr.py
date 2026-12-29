"""Unit tests for combining whole joined rows with computed `.columns(...)` in `.into(Model)`."""

import importlib

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from tests.test_support.dorm import Booking, Dormitory, Guest, Room

_cj = importlib.import_module("pgdorm.query._compile._compile_json")
_qi = importlib.import_module("pgdorm.query._internal")


class _RoomDormHit(BaseModel):
    room: Room
    dormitory: Dormitory
    score: int


class _OptHit(BaseModel):
    room: Room | None = None
    dormitory: Dormitory | None = None
    score: int


class _UncoveredOptDto(BaseModel):
    score: int
    ghost: str | None = None


def test_into_combines_whole_joined_rows_with_computed_columns() -> None:
    score = (Room.floor * 10).alias("score")
    q = pgd.select(Room).join(Dormitory).columns(score).into(_RoomDormHit)
    compiled = pgd.compile(q)
    assert "room.room_id" in compiled.sql
    assert "dormitory.dormitory_id" in compiled.sql
    assert "AS score" in compiled.sql

    # Server JSON mode compiles the combined NestedIntoPlan cleanly
    j = _cj.compile_server_json(compiled, single=False)
    assert j is not None
    assert "'room'" in j.sql
    assert "'dormitory'" in j.sql
    assert "'score'" in j.sql

    # Hydrator builds both Room, Dormitory, and score cleanly
    target = _qi.hydration_target(q)
    assert target is not None
    # Also works with optional fields on LEFT JOIN
    q_left = pgd.select(Room).left_join(Dormitory).columns(score).into(_OptHit)
    c_left = pgd.compile(q_left)
    assert "room.room_id" in c_left.sql
    assert "dormitory.dormitory_id" in c_left.sql
    assert "AS score" in c_left.sql


def test_into_rejects_uncovered_optional_field_and_table_in_columns() -> None:
    score = (Room.floor * 10).alias("score")
    # Uncovered optional field on flat .into() raises at build time instead of silent None
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Field 'ghost'.*does not match"):
        pgd.select(Room).columns(score).into(_UncoveredOptDto)

    # Uncovered field alongside joined table also raises at build time
    class _BadCombined(BaseModel):
        room: Room
        score: int
        missing: float | None = None

    with pytest.raises(pgd.errors.QueryBuildError, match=r"Field 'missing'.*does not match"):
        pgd.select(Room).join(Dormitory).columns(score).into(_BadCombined)

    # Passing a Table directly to .columns(...) fails immediately with guidance
    with pytest.raises(pgd.errors.QueryBuildError, match=r"\.into\(Model\)"):
        pgd.select(Room).join(Dormitory).columns(Room, Dormitory.name)  # ty: ignore[no-matching-overload]

    # Reference Booking/Guest to keep imports clean if needed
    assert Booking.__pg_meta__.table == "booking"
    assert Guest.__pg_meta__.table == "guest"
