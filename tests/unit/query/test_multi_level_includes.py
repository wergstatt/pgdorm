"""Unit tests for composable `pgd.include(...)`, multi-level includes, and packed hydration."""

import importlib
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

import pytest
from pydantic import BaseModel, Field

import pgdorm as pgd
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
)
from tests.test_support.ext_fixtures import ExtSchemaAccount
from tests.test_support.model_fixtures import ScheduleBooking, ScheduleSlot
from tests.test_support.rbac_fixtures import MembershipWindow, Workspace

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _AssignDto:
    room_assignment_id: int
    booking_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomDto:
    assignments: tuple[_AssignDto, ...]
    room_id: int
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormDto:
    dormitory_id: int
    name: str
    rooms: list[_RoomDto]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RegionDto:
    region_id: int
    code: str
    dormitories: list[_DormDto]


class _PydRoom(BaseModel):
    room_id: int
    room_num: str = Field(alias="number")
    assignments: list[_AssignDto]


class _PydDorm(BaseModel):
    dormitory_id: int
    title: str = Field(alias="name")
    rooms: list[_PydRoom]


class _PydRegion(BaseModel):
    region_id: int
    code: str
    dormitories: list[_PydDorm]


class _BadDormMissingScalar(BaseModel):
    dormitory_id: int
    nonexistent_col: str
    rooms: list[_RoomDto]


class _BadDormUnmappedChild(BaseModel):
    dormitory_id: int
    name: str


class _BadDormUnknownChild(BaseModel):
    dormitory_id: int
    name: str
    ghosts: list[_AssignDto]


class _BadRegionTableWithChild(BaseModel):
    region_id: int
    dormitories: list[Dormitory]


class _OnlyRoomsContainer(BaseModel):
    rooms: list[_RoomDto]


class _RegionOnlyRooms(BaseModel):
    region_id: int
    dormitory: list[_OnlyRoomsContainer]


class _RegionTwoDorms(BaseModel):
    region_id: int
    dorm: list[_DormDto]


class _SchedBookingDto(NamedTuple):
    schedule_booking_id: int
    resource_id: int
    during: pgd.types.Range[date]


class _SchedSlotDto(BaseModel):
    resource_id: int
    during: pgd.types.Range[date]
    bookings: list[_SchedBookingDto]


class _SchedRootDto(BaseModel):
    resource_id: int
    slots: list[_SchedSlotDto]


class _DormMinimalDto(BaseModel):
    name: str
    rooms: list[_RoomDto]


class _RegionMinimalDto(BaseModel):
    code: str
    dormitories: list[_DormMinimalDto]


def test_include_builder_validation_and_nesting_hints() -> None:
    with pytest.raises(TypeError, match=r"include\(\) expects a pg\.Table"):
        pgd.include("not_a_table")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires at least one pg\.include"):
        pgd.include(Dormitory).include()
    with pytest.raises(TypeError, match=r"IncludeBuilder\.include\(\) expects pg\.include"):
        pgd.include(Dormitory).include(Room)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires at least one pg\.include"):
        pgd.select(Region).include()
    with pytest.raises(TypeError, match=r"wrap tables as \.include\(pg\.include\(Room"):
        pgd.select(Region).include(Room)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"Select\.include\(\) expects pg\.include"):
        pgd.select(Region).include(123)  # ty: ignore[invalid-argument-type]

    # Flat nesting hint (direct, through=, and multi-hop)
    with pytest.raises(
        pgd.errors.JoinLintError,
        match=(
            r"relates to included 'dormitory' — "
            r"nest it via pg\.include\(Dormitory\)\.include\(pg\.include\(Room\)\)"
        ),
    ):
        pgd.select(Region).include(pgd.include(Dormitory), pgd.include(Room))
    with pytest.raises(
        pgd.errors.JoinLintError,
        match=(
            r"relates to included 'room' — "
            r"nest it via pg\.include\(Room\)\.include\(pg\.include\(RoomAssignment\)\)"
        ),
    ):
        pgd.select(Region).include(
            pgd.include(Dormitory).include(pgd.include(Room)),
            pgd.include(RoomAssignment),
        )
    with pytest.raises(
        pgd.errors.JoinLintError,
        match=(
            r"relates to included 'booking' — "
            r"nest it via pg\.include\(Booking\)\.include\(pg\.include\(Guest\)\)"
        ),
    ):
        pgd.select(Region).include(
            pgd.include(Dormitory).include(pgd.include(Booking)),
            pgd.include(Guest, through=BookingGuest),
        )
    # Duplicate sibling alias at depth 2
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate"):
        pgd.select(Region).include(
            pgd.include(Dormitory).include(
                pgd.include(Room, alias="r"),
                pgd.include(Room, alias="r"),
            )
        )

    # Unindexed FK at depth 2 raises JoinLintError unless allow_seq_scan is declared
    class _WsChildDto(BaseModel):
        workspace_id: int
        membership_window: list[MembershipWindow]

    class _WsRootDto(BaseModel):
        workspace_id: int
        ws2: list[_WsChildDto]

    ws2 = Workspace.alias("ws2")
    q_unidx = (
        pgd.select(Workspace)
        .include(
            pgd.include(ws2, on=ws2.workspace_id == Workspace.workspace_id).include(
                pgd.include(MembershipWindow)
            )
        )
        .into(_WsRootDto)
    )
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(q_unidx)
    assert "_inc_0_0_r" in pgd.compile(q_unidx.allow_seq_scan(reason="test")).sql


def test_multi_level_into_validation_and_edge_cases() -> None:
    nested_q = pgd.select(Region).include(
        pgd.include(Dormitory).include(
            pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
        )
    )
    # Table element cannot map nested children
    with pytest.raises(pgd.errors.QueryBuildError, match="require a row-model DTO"):
        nested_q.into(_BadRegionTableWithChild)

    # Missing scalar field inside nested DTO
    class _RegBadScalar(BaseModel):
        region_id: int
        dormitory: list[_BadDormMissingScalar]

    with pytest.raises(pgd.errors.QueryBuildError, match="nonexistent_col"):
        nested_q.into(_RegBadScalar)

    # Unmapped nested child include
    class _RegUnmapped(BaseModel):
        region_id: int
        dormitories: list[_BadDormUnmappedChild]

    with pytest.raises(pgd.errors.QueryBuildError, match="are not mapped on _BadDormUnmappedChild"):
        nested_q.into(_RegUnmapped)

    # DTO collection field without matching nested include
    class _RegUnknownChild(BaseModel):
        region_id: int
        dormitories: list[_BadDormUnknownChild]

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any nested"):
        pgd.select(Region).include(pgd.include(Dormitory)).into(_RegUnknownChild)

    # Pure-collection child DTO matched by alias (and unmatched when alias differs)
    pure_sql = pgd.compile(nested_q.into(_RegionOnlyRooms)).sql
    assert "array_agg(ROW(_inc_0_0_a._items))" in pure_sql

    class _RegUnmatchedPure(BaseModel):
        region_id: int
        wrong_name: list[_OnlyRoomsContainer]

    with pytest.raises(pgd.errors.QueryBuildError, match=r"does not match any \.include"):
        nested_q.into(_RegUnmatchedPure)

    # Ambiguous nested DTO match when two includes share the same target table
    two_dorms = pgd.select(Region).include(
        pgd.include(Dormitory, alias="d1").include(
            pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
        ),
        pgd.include(Dormitory, alias="d2").include(
            pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
        ),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="ambiguously matches multiple includes"):
        two_dorms.into(_RegionTwoDorms)

    # Conflicting nested projections bound to same include alias on sibling DTO fields
    class _RoomAlt(BaseModel):
        number: str
        assignments: list[_AssignDto]

    class _DormAlt(BaseModel):
        dormitory_id: int
        name: str
        rooms: list[_RoomAlt]

    q_single_dorm = pgd.select(Region).include(
        pgd.include(Dormitory, alias="d").include(
            pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
        )
    )

    class _RegConflictAlias(BaseModel):
        region_id: int
        first: list[_DormDto] = Field(alias="d")
        second: list[_DormAlt] = Field(alias="d")

    with pytest.raises(pgd.errors.QueryBuildError, match="conflicting projections"):
        q_single_dorm.into(_RegConflictAlias)

    # SELECT DISTINCT omitting parent key with nested includes rejected in both binary & JSON
    q_dist_bad = (
        pgd.select(Region)
        .distinct()
        .columns(Region.code)
        .include(
            pgd.include(Dormitory).include(
                pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
            )
        )
        .into(_RegionMinimalDto)
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="SELECT DISTINCT with nested includes"):
        pgd.compile(q_dist_bad)
    json_mod = importlib.import_module("pgdorm.query._compile._compile_json")
    fake_compiled = pgd.compile(pgd.select(Region).columns(Region.code))
    from dataclasses import replace

    with pytest.raises(pgd.errors.QueryBuildError, match="SELECT DISTINCT with nested includes"):
        json_mod.compile_server_json(replace(fake_compiled, stmt_ast=q_dist_bad), single=False)


def test_multi_level_sql_json_and_coverage_unit_branches() -> None:
    nested_mod = importlib.import_module("pgdorm.query._compile._compile_nested_inc")
    inc_mod = importlib.import_module("pgdorm.query._compile._compile_includes")
    sel_inc_mod = importlib.import_module("pgdorm.query._compile._compile_select_inc")
    json_mod = importlib.import_module("pgdorm.query._compile._compile_json")
    from pgdorm.testing import inspect_coverage

    # pick_unique_cte collision loop
    used = {"_inc_r", "_inc_r_1"}
    assert nested_mod.pick_unique_cte("_inc_r", used) == "_inc_r_2"

    # packed_record_item custom cast (scalar + array)
    assert inc_mod.packed_record_item("x", ExtSchemaAccount.email) == "cast(x AS TEXT)"
    assert inc_mod.packed_record_item("x", ExtSchemaAccount.aliases) == "cast(x AS TEXT[])"
    assert inc_mod.packed_record_item("x", Room.amenities) == "x"

    # Default multi-level slot builder preserves xmin & recursive packed_record flags
    q_no_into = pgd.select(Region).include(
        pgd.include(Dormitory).include(
            pgd.include(Room),
            pgd.include(FrontDeskNote),
        )
    )
    default_pairs = sel_inc_mod._effective_include_slots(q_no_into)
    assert default_pairs[0][1].packed_record is True
    assert "xmin" in default_pairs[0][1].children[1].col_names

    # Unprojected parent keys + non-projected expression order_by + NULLS LAST + aliased order_by
    dorm_a = Dormitory.alias("d_a")
    q_expr_ob = (
        pgd.select(Region)
        .include(
            pgd.include(
                dorm_a,
                alias="dormitories",
                order_by=(dorm_a.name.desc(nulls_last=True), dorm_a.dormitory_id + 1),
            ).include(
                pgd.include(
                    Room,
                    order_by=(Room.number.asc(nulls_first=True),),
                    limit=2,
                ).include(pgd.include(RoomAssignment, alias="assignments"))
            )
        )
        .into(_RegionMinimalDto)
    )
    c_expr = pgd.compile(q_expr_ob)
    assert "NULLS LAST" in c_expr.sql
    assert "NULLS FIRST" in c_expr.sql
    assert "_ob1" in c_expr.sql
    # collect_select_join_children visits nested where/on/order_by expressions
    p_ref = pgd.param("min_w", int)
    q_param = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory).include(
                pgd.include(Room, where=Room.max_weight_kg >= p_ref).include(
                    pgd.include(RoomAssignment, alias="assignments")
                )
            )
        )
        .into(_RegionDto)
    )
    assert pgd.compile(q_param).param_names == ("min_w",)

    # Composite FK at depth 2 emits tuple IN (SELECT DISTINCT ...)
    slot_a = ScheduleSlot.alias("slot_sub")
    q_comp = (
        pgd.select(ScheduleSlot)
        .include(
            pgd.include(
                slot_a,
                alias="slots",
                on=slot_a.resource_id == ScheduleSlot.resource_id,
            ).include(pgd.include(ScheduleBooking, alias="bookings"))
        )
        .allow_seq_scan(reason="composite temporal FK test")
        .into(_SchedRootDto)
    )
    c_comp = pgd.compile(q_comp)
    assert "_pgd_rid" in c_comp.sql
    assert "SELECT DISTINCT" in c_comp.sql
    assert " IN (" in c_comp.sql
    # Server JSON with on= at depth 1 and composite key at depth 2
    j_comp = json_mod.compile_server_json(c_comp, single=False)
    assert "_pgd_rid" in j_comp.sql
    assert "json_agg(" in j_comp.sql

    # on= at depth 2 under a limit= parent (hits _render_limit_rows_body needs_rid + _on_rows)
    q_on_d2 = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory, order_by=Dormitory.code.asc(), limit=2).include(
                pgd.include(
                    Room,
                    on=Room.dormitory_id == Dormitory.dormitory_id,
                    order_by=Room.number.asc(),
                    limit=2,
                ).include(
                    pgd.include(
                        RoomAssignment,
                        alias="assignments",
                        on=RoomAssignment.room_id == Room.room_id,
                    )
                )
            )
        )
        .into(_PydRegion)
    )
    c_on_d2 = pgd.compile(q_on_d2)
    assert "row_number() OVER () AS _rid" in c_on_d2.sql
    j_on_d2 = json_mod.compile_server_json(c_on_d2, single=True)
    assert "'room_num'" in j_on_d2.sql
    assert "'title'" in j_on_d2.sql

    # SQL AST coverage probes for nested includes (equi, through=, and on=)
    class _CovBook(BaseModel):
        booking_id: int
        guests: list[Guest]

    class _CovDorm(BaseModel):
        dormitory_id: int
        booking: list[_CovBook]

    class _CovReg(BaseModel):
        region_id: int
        dormitory: list[_CovDorm]

    q_cov_through = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory, where=Dormitory.country == "PT").include(
                pgd.include(Booking).include(
                    pgd.include(
                        Guest,
                        through=BookingGuest,
                        alias="guests",
                        where=Guest.peanut_points >= 0,
                    )
                )
            )
        )
        .into(_CovReg)
    )
    cov_plan = inspect_coverage(q_cov_through)
    frags = {b.sql_fragment for b in cov_plan.branches}
    assert "include(dormitory)" in frags
    assert "include(dormitory.booking)" in frags
    assert "include(dormitory.booking.guests)" in frags

    # Coverage probe for through= parent with nested child + on= child
    class _CovRoom(BaseModel):
        room_id: int
        front_desk_note: list[FrontDeskNote]

    class _CovBk(BaseModel):
        booking_id: int
        room: list[_CovRoom]

    q_cov_th_parent = (
        pgd.select(Booking)
        .include(
            pgd.include(
                Room,
                through=RoomAssignment,
                where=Room.out_of_service.is_false(),
            ).include(pgd.include(FrontDeskNote, on=FrontDeskNote.room_id == Room.room_id))
        )
        .into(_CovBk)
    )
    cov_th_plan = inspect_coverage(q_cov_th_parent)
    th_frags = {b.sql_fragment for b in cov_th_plan.branches}
    assert "include(room)" in th_frags
    assert "include(room.front_desk_note)" in th_frags
    # Coverage probe for through= parent without where + on= parent with nested child
    q_cov_th_plain = (
        pgd.select(Booking)
        .include(pgd.include(Room, through=RoomAssignment).include(pgd.include(FrontDeskNote)))
        .into(_CovBk)
    )
    assert "include(room.front_desk_note)" in {
        b.sql_fragment for b in inspect_coverage(q_cov_th_plain).branches
    }
    q_cov_on_parent = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory, on=Dormitory.region_id == Region.region_id).include(
                pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
            )
        )
        .into(_RegionDto)
    )
    assert "include(dormitory.room)" in {
        b.sql_fragment for b in inspect_coverage(q_cov_on_parent).branches
    }


def test_row_program_packed_record_edge_cases() -> None:
    rp = importlib.import_module("pgdorm.runtime._primitives._row_program")
    targets = importlib.import_module("pgdorm.query._clauses._into_targets")
    wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    # Empty col_indices packed slot returns empty list/tuple cleanly
    empty_slot = targets.NestedIncludeSlot(
        field_name="items",
        alias="items",
        elem_cls=_AssignDto,
        col_indices=(),
        col_names=("room_assignment_id", "booking_id"),
        as_tuple=True,
        packed_record=True,
    )
    plan = targets.NestedIntoPlan(
        model_cls=_RoomDto,
        is_table=False,
        optional=False,
        presence_indices=(0,),
        scalars=(
            targets.NestedScalarSlot(field_name="room_id", col_index=0),
            targets.NestedScalarSlot(field_name="number", col_index=1),
        ),
        children=(),
        includes=(
            targets.NestedIncludeSlot(
                field_name="assignments",
                alias="assignments",
                elem_cls=_AssignDto,
                col_indices=(),
                col_names=("room_assignment_id", "booking_id"),
                as_tuple=True,
                packed_record=True,
            ),
        ),
        field_order=("assignments", "room_id", "number"),
    )
    _ = empty_slot
    maker = rp.row_maker(
        targets.NestedIntoTarget(plan=plan),
        (
            wt.ColumnDesc(name="room_id", type_oid=23, format_code=1),
            wt.ColumnDesc(name="number", type_oid=25, format_code=1),
        ),
    )
    assert maker((10, "101")) == _RoomDto(assignments=(), room_id=10, number="101")

    # Dataclass root with nested Pydantic child exercises batch validator inside packed slot
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DcRootWithPyd:
        region_id: int
        dormitories: list[_PydDorm]

    q_mix = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory).include(
                pgd.include(Room).include(pgd.include(RoomAssignment, alias="assignments"))
            )
        )
        .into(_DcRootWithPyd)
    )
    assert isinstance(q_mix.into_target, targets.NestedIntoTarget)
    cols = (
        wt.ColumnDesc(name="region_id", type_oid=23, format_code=1),
        wt.ColumnDesc(name="_items", type_oid=2287, format_code=1),
    )
    rows = rp.hydrate(
        q_mix.into_target,
        [(1, [(10, "Lisbon", [(100, "101", [(1000, 5)]), (101, "102", None)])])],
        cols,
    )
    assert len(rows) == 1
    row0 = rows[0]
    assert isinstance(row0, _DcRootWithPyd)
    assert row0.dormitories[0].title == "Lisbon"
    assert row0.dormitories[0].rooms[0].room_num == "101"
    assert row0.dormitories[0].rooms[0].assignments == [
        _AssignDto(room_assignment_id=1000, booking_id=5)
    ]
    assert row0.dormitories[0].rooms[1].assignments == []

    # STI variants counted recursively through nested include slots
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingPayDto:
        booking_id: int
        payments: list[Payment]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormBookDto:
        dormitory_id: int
        bookings: list[_BookingPayDto]

    q_sti = (
        pgd.select(Dormitory)
        .include(
            pgd.include(Booking, alias="bookings").include(pgd.include(Payment, alias="payments"))
        )
        .into(_DormBookDto)
    )
    assert isinstance(q_sti.into_target, targets.NestedIntoTarget)
    assert rp._count_variants(q_sti.into_target) >= 2
