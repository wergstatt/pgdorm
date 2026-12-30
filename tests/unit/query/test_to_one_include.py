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
    from typing import Any

    target: Any = _qi.hydration_target(q)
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
    t_opt: Any = _qi.hydration_target(q_opt)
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


def test_to_one_include_columns_dto_json_and_ast_edge_branches() -> None:
    import importlib
    from dataclasses import dataclass

    from tests.test_support.model_fixtures import (
        ReadParityCardPay,
        ReadParityKindType,
        ReadParityPay,
    )

    # 1. Explicit .columns(...) + to-one .include(...) + collection .include(...)
    @dataclass(frozen=True, slots=True)
    class _RoomBriefDto:
        room_id: int
        number: str

    @dataclass(frozen=True, slots=True)
    class _DormColIncDto:
        dormitory_id: int
        region: _RegionDto | None
        rooms: list[_RoomBriefDto]
        tag: str = "default-tag"

    q_col_inc = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id)
        .include(pgd.include(Region, where=Region.code != ""), pgd.include(Room, alias="rooms"))
        .into(_DormColIncDto)
    )
    sql_col_inc = pgd.compile(q_col_inc).sql
    assert "LEFT JOIN" in sql_col_inc
    assert "array_agg" in sql_col_inc

    # Unmatched collection field in .columns(...).into(DTO) with nested model
    @dataclass(frozen=True, slots=True)
    class _DormUnmatchedColl:
        dormitory_id: int
        region: _RegionDto | None
        ghosts: list[_RoomBriefDto]

    with pytest.raises(pgd.errors.QueryBuildError, match=r"does not match any \.include"):
        (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id)
            .include(pgd.include(Region))
            .into(_DormUnmatchedColl)
        )

    # Collision between .columns(...) and .include(...) alias
    with pytest.raises(pgd.errors.QueryBuildError, match=r"collides between \.columns"):
        (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.name.alias("rooms"))
            .include(pgd.include(Room, alias="rooms"))
            .into(_DormColIncDto)
        )

    # Non-type union field in _match_to_one_include returns None; non-matching class returns None
    res_mod = importlib.import_module("pgdorm.query._ast._into_resolver")
    bind_mod = importlib.import_module("pgdorm.query._ast._into_bindings")
    fspec_union = bind_mod.RowModelField(py_name="x", candidates=("x",), annotation=int | str)
    inc_reg = q_col_inc.includes[0]
    assert res_mod._match_to_one_include(fspec_union, "D", (inc_reg,)) is None
    fspec_other = bind_mod.RowModelField(py_name="g", candidates=("g",), annotation=_RoomBriefDto)
    assert res_mod._match_to_one_include(fspec_other, "D", (inc_reg,)) is None

    # 2. Non-explicit-columns nested to-one include (_into_bindings & _compile_includes)
    @dataclass(frozen=True, slots=True)
    class _RoomNestedToOneDto:
        room_id: int
        dormitory: _DormBriefDto

    q_nested_to1 = pgd.select(Room).include(pgd.include(Dormitory)).into(_RoomNestedToOneDto)
    assert "LEFT JOIN" in pgd.compile(q_nested_to1).sql

    # Explicit nested DTO with to-one include inside .include(...) child
    @dataclass(frozen=True, slots=True)
    class _DormWithRoomAndParent:
        dormitory_id: int
        region: _RegionDto | None
        rooms: list[_RoomNestedToOneDto]

    q_deep = (
        pgd.select(Dormitory)
        .include(
            pgd.include(Region),
            pgd.include(Room, alias="rooms").include(pgd.include(Dormitory)),
        )
        .into(_DormWithRoomAndParent)
    )
    c_deep = pgd.compile(q_deep)
    assert "LEFT JOIN" in c_deep.sql

    # 3. JsonMode.SERVER with to-one include (both distinct=False and distinct=True)
    c_json = _cj.compile_server_json(
        pgd.compile(pgd.select(Room).include(pgd.include(Dormitory)).into(_RoomNestedToOneDto)),
        single=False,
    )
    assert "json_build_object" in c_json.sql
    c_json_dist = _cj.compile_server_json(
        pgd.compile(
            pgd.select(Room).distinct().include(pgd.include(Dormitory)).into(_RoomNestedToOneDto)
        ),
        single=False,
    )
    assert "::jsonb" in c_json_dist.sql

    # 4. _select_joins._is_target_key_unique & _is_to_one_include edge branches
    from typing import Any

    sj: Any = importlib.import_module("pgdorm.query._ast._select_joins")
    assert sj._is_target_key_unique(Region, ()) is False
    assert sj._is_target_key_unique(Region, ("code",)) is True
    assert sj._is_target_key_unique(Room, ("dormitory_id", "number")) is True
    assert sj._is_target_key_unique(Dormitory, ("name",)) is False
    from types import SimpleNamespace

    assert sj._resolve_to_one_include_meta(
        (), Region, SimpleNamespace(left_alias="missing"), where_expr=None
    ) == (False, False)

    # 5. _insert / _insert_helpers / _merge / _writer / _model edge branches
    ins_mod = importlib.import_module("pgdorm.query._ast._insert")
    with pytest.raises(TypeError, match="expects a sequence of rows"):
        ins_mod.build_insert_many(Region, "not-a-seq")

    ins_h = importlib.import_module("pgdorm.query._ast._insert_helpers")
    card_meta = ReadParityCardPay.__pg_meta__
    assert card_meta.inheritance is not None
    disc_name = card_meta.inheritance.discriminator_col
    assert disc_name is not None
    card_pk = card_meta.columns[card_meta.pk_order[0]]
    card_disc = card_meta.columns[disc_name]
    root_pk = ReadParityPay.__pg_meta__.columns[ReadParityPay.__pg_meta__.pk_order[0]]
    root_disc = ReadParityPay.__pg_meta__.columns[disc_name]
    with pytest.raises(pgd.errors.QueryBuildError):
        pgd.insert(ReadParityCardPay).from_select(
            pgd.select(ReadParityPay).columns(root_pk, root_disc), columns=(card_pk, card_disc)
        )
    ins_h.validate_from_select_sti_disc(
        ReadParityCardPay,
        (card_pk.name, disc_name),
        pgd.select(ReadParityPay).columns(root_pk, pgd.lit(ReadParityKindType.CARD)),
    )
    with pytest.raises(pgd.errors.QueryBuildError):
        ins_h.validate_from_select_sti_disc(
            ReadParityCardPay,
            (card_pk.name, disc_name),
            pgd.select(ReadParityPay),
        )

    merge_mod = importlib.import_module("pgdorm.query._ast._merge")
    v_card = card_meta.variant
    assert merge_mod._is_matching_disc_value(pgd.lit(v_card).alias("k"), v_card) is True
    assert merge_mod._is_matching_disc_value(pgd.lit(v_card).to_expr_node(), v_card) is True
    assert merge_mod._is_matching_disc_value(v_card, v_card) is True
    merge_mod._validate_sti_disc_assignments(
        ReadParityCardPay, ((disc_name, v_card),), context="MERGE"
    )

    w_mod = importlib.import_module("pgdorm.query._compile._writer")
    with pytest.raises(pgd.errors.QueryBuildError, match="non-negative integer"):
        w_mod.SqlWriter().bind_limit_or_offset("bad", label="limit()")

    # Model RBAC dedup and inherited append_only
    r_dup = pgd.Role("r_dup_cov")
    g1 = pgd.Grant.schema("core")
    reg_dedup = pgd.Registry(Region, roles={r_dup: (g1, g1)})
    assert len(reg_dedup.role_grants[r_dup]) == 1

    from dataclasses import replace

    mb_mod = importlib.import_module("pgdorm.model._schema._meta_build")

    class _AbstractAoBase:
        __pg_meta__ = replace(Region.__pg_meta__, append_only=True)

    inh = mb_mod.extract_inherited_meta((_AbstractAoBase,))
    assert inh.append_only is True
