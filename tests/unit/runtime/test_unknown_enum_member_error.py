"""Unit tests for UnknownEnumMemberError on TypeTable and Enum hydration paths."""

import importlib
from dataclasses import dataclass
from enum import Enum

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Dormitory, Room, RoomCategory, RoomCategoryType

pytestmark = pytest.mark.unit


class _CustomColor(Enum):
    RED = "red"
    BLUE = "blue"


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomCatDto:
    room_id: int
    room_category_type_id: RoomCategory


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormWithRoomsDto:
    dormitory_id: int
    rooms: list[_RoomCatDto]


def test_unknown_type_table_member_whole_row_scalar_dto_and_include() -> None:
    prim = importlib.import_module("pgdorm.runtime._primitives")
    q_int = importlib.import_module("pgdorm.query._internal")
    col_desc = prim.ColumnDesc

    # 1. Whole Table row hydration
    cols_room = (
        col_desc(name="room_id", type_oid=20),
        col_desc(name="room_category_type_id", type_oid=21),
    )
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_row:
        prim.hydrate_decoded_rows([(1, 999)], cols_room, target=Room)
    assert exc_row.value.enum_type is RoomCategory
    assert exc_row.value.value == 999
    assert exc_row.value.table == "room"
    assert exc_row.value.column == "room_category_type_id"
    assert "room.room_category_type_id" in str(exc_row.value)
    assert "does not know" in str(exc_row.value)

    # 2. Direct TypeTable selection
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_tt:
        prim.hydrate_decoded_rows(
            [(999,)],
            (col_desc(name="room_category_type_id", type_oid=21),),
            target=RoomCategoryType,
        )
    assert exc_tt.value.enum_type is RoomCategoryType
    assert exc_tt.value.value == 999

    # 3. Single column projection (TuplePostTarget)
    q_col = pgd.select(Room).columns(Room.room_category_type_id)
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_col:
        prim.hydrate_decoded_rows(
            [(999,)],
            (col_desc(name="room_category_type_id", type_oid=21),),
            target=q_int.hydration_target(q_col),
        )
    assert exc_col.value.enum_type is RoomCategory
    assert exc_col.value.table == "room"
    assert exc_col.value.column == "room_category_type_id"

    # 4. Flat .into(DTO)
    q_dto = pgd.select(Room).columns(Room.room_id, Room.room_category_type_id).into(_RoomCatDto)
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_dto:
        prim.hydrate_decoded_rows(
            [(1, 999)],
            cols_room,
            target=q_int.hydration_target(q_dto),
        )
    assert exc_dto.value.enum_type is RoomCategory
    assert exc_dto.value.value == 999
    assert exc_dto.value.column == "room_category_type_id"

    # 5. Nested include()
    q_inc = pgd.select(Dormitory).include(pgd.include(Room, alias="rooms")).into(_DormWithRoomsDto)
    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_inc:
        prim.hydrate_decoded_rows(
            [(10, [1], [999])],
            (
                col_desc(name="dormitory_id", type_oid=20),
                col_desc(name="__inc_rooms__room_id", type_oid=1016),
                col_desc(name="__inc_rooms__room_category_type_id", type_oid=1005),
            ),
            target=q_int.hydration_target(q_inc),
        )
    assert exc_inc.value.enum_type is RoomCategory
    assert exc_inc.value.value == 999


def test_unknown_pg_enum_member_raises_unknown_enum_member_error() -> None:
    tp = importlib.import_module("pgdorm.runtime._primitives._pg_text_parse")

    with pytest.raises(pgd.errors.UnknownEnumMemberError) as exc_info:
        tp.coerce_enum_post("chartreuse", _CustomColor, "widget.color")
    assert exc_info.value.enum_type is _CustomColor
    assert exc_info.value.value == "chartreuse"
    assert exc_info.value.table == "widget"
    assert exc_info.value.column == "color"
    assert isinstance(exc_info.value, ValueError)
    assert isinstance(exc_info.value, pgd.errors.PgdormError)
