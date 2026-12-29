"""Unit tests for to-one parent FK `pgd.include()` (singular objects, JSON, and nesting)."""

import importlib

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from tests.test_support.dorm import Booking, Dormitory, Guest, Region, Room

_cj = importlib.import_module("pgdorm.query._compile._compile_json")
_qi = importlib.import_module("pgdorm.query._internal")
_rp = importlib.import_module("pgdorm.runtime._primitives._row_program")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")


class _RegionDto(BaseModel):
    region_id: int
    code: str


class _DormBriefDto(BaseModel):
    dormitory_id: int
    name: str


class _DormWithRegionDto(BaseModel):
    dormitory_id: int
    name: str
    region: _RegionDto | None


class _RoomWithDormDto(BaseModel):
    room_id: int
    number: str
    dormitory: _DormBriefDto


class _RoomWithOptDormDto(BaseModel):
    room_id: int
    number: str
    dormitory: _DormBriefDto | None


class _RoomWithDormAndRegionDto(BaseModel):
    room_id: int
    number: str
    dormitory: _DormWithRegionDto


class _DormWithRoomsAndRegionDto(BaseModel):
    dormitory_id: int
    name: str
    region: _RegionDto | None
    rooms: list[Room]


def test_to_one_parent_fk_include_compiles_without_agg_or_group_by() -> None:
    # Room.dormitory_id is NOT NULL -> non-optional singular _DormBriefDto accepted
    q = pgd.select(Room).include(pgd.include(Dormitory)).into(_RoomWithDormDto)
    c = pgd.compile(q)
    assert "array_agg" not in c.sql
    assert "GROUP BY" not in c.sql

    # JsonMode.SERVER emits direct json_build_object without per-include '[]'::json or GROUP BY
    j = _cj.compile_server_json(c, single=False)
    assert j is not None
    assert "'dormitory', _c0.items" in j.sql
    assert "GROUP BY" not in j.sql
    j_single = _cj.compile_server_json(c, single=True)
    assert j_single is not None
    assert "'[]'::json" not in j_single.sql

    # Binary hydration produces singular _DormBriefDto (not list)
    target = _qi.hydration_target(q)
    cols = (
        _wt.ColumnDesc(name="room_id", type_oid=20, format_code=1),
        _wt.ColumnDesc(name="number", type_oid=25, format_code=1),
        _wt.ColumnDesc(name="_a0", type_oid=20, format_code=1),
        _wt.ColumnDesc(name="_a1", type_oid=25, format_code=1),
    )
    out = _rp.hydrate(target, [(10, "101", 1, "North")], cols)
    assert out == [
        _RoomWithDormDto(
            room_id=10, number="101", dormitory=_DormBriefDto(dormitory_id=1, name="North")
        )
    ]

    # Nullable FK Dormitory.region_id -> Region requires _RegionDto | None and hydrates None
    q_opt = pgd.select(Dormitory).include(pgd.include(Region)).into(_DormWithRegionDto)
    t_opt = _qi.hydration_target(q_opt)
    d_cols = (
        _wt.ColumnDesc(name="dormitory_id", type_oid=20, format_code=1),
        _wt.ColumnDesc(name="name", type_oid=25, format_code=1),
        _wt.ColumnDesc(name="_a0", type_oid=20, format_code=1),
        _wt.ColumnDesc(name="_a1", type_oid=25, format_code=1),
    )
    out_none = _rp.hydrate(t_opt, [(10, "North", None, None)], d_cols)
    assert out_none == [_DormWithRegionDto(dormitory_id=10, name="North", region=None)]


def test_nested_to_one_chain_and_mixed_to_many_with_to_one() -> None:
    # Room -> Dormitory (required) -> Region (nullable) 2-hop to-one chain
    q_chain = (
        pgd.select(Room)
        .include(pgd.include(Dormitory).include(pgd.include(Region)))
        .into(_RoomWithDormAndRegionDto)
    )
    c_chain = pgd.compile(q_chain)
    assert "array_agg" not in c_chain.sql
    assert "GROUP BY" not in c_chain.sql
    j_chain = _cj.compile_server_json(c_chain, single=True)
    assert j_chain is not None
    assert "'[]'::json" not in j_chain.sql
    assert "GROUP BY" not in j_chain.sql

    # Non-optional field on nullable FK rejected
    class _BadReqRegion(BaseModel):
        dormitory_id: int
        region: _RegionDto

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as optional"):
        pgd.select(Dormitory).include(pgd.include(Region)).into(_BadReqRegion)

    # Filtered to-one on NOT NULL FK also requires optional (Model | None)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as optional"):
        pgd.select(Room).include(pgd.include(Dormitory, where=Dormitory.name == "North")).into(
            _RoomWithDormDto
        )

    q_filt = (
        pgd.select(Room)
        .include(pgd.include(Dormitory, where=Dormitory.name == "North"))
        .into(_RoomWithOptDormDto)
    )
    assert "LEFT JOIN" in pgd.compile(q_filt).sql

    # List type on a to-one parent FK include is rejected with clear suggestion
    class _BadListRoom(BaseModel):
        room_id: int
        dormitory: list[_DormBriefDto]

    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"declare field 'dormitory' as '_DormBriefDto'"
    ):
        pgd.select(Room).include(pgd.include(Dormitory)).into(_BadListRoom)

    # Nullable self-FK Region.parent_region_id -> Region requires optional
    parent_reg = Region.alias("parent_region")

    class _RegWithParent(BaseModel):
        region_id: int
        parent_region: _RegionDto | None

    q_self = (
        pgd.select(Region)
        .include(pgd.include(parent_reg, via=Region.parent_region_id))
        .into(_RegWithParent)
    )
    assert "GROUP BY" not in pgd.compile(q_self).sql

    # Mixed: Dormitory -> to-one Region AND to-many Room
    q_mix = (
        pgd.select(Dormitory)
        .include(pgd.include(Region), pgd.include(Room, alias="rooms"))
        .into(_DormWithRoomsAndRegionDto)
    )
    c_mix = pgd.compile(q_mix)
    assert "array_agg" in c_mix.sql

    # order_by / limit rejected on to-one parent FK include
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot use order_by= or limit="):
        pgd.select(Dormitory).include(pgd.include(Region, order_by=Region.code))

    # Reference Booking/Guest to keep fixtures checked
    assert Booking.__pg_meta__.table == "booking"
    assert Guest.__pg_meta__.table == "guest"
