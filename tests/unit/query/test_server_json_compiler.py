"""Unit tests for the decorrelated CTE Server JSON compiler (`_compile_json`)."""

import importlib
import inspect
from dataclasses import dataclass
from typing import ClassVar

import pytest
from pydantic import BaseModel, Field

import pgdorm as pgd
import pgdorm.typing as pgt
from pgdorm.enums import JsonMode, LateralJoinKind
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    Charge,
    Dormitory,
    Guest,
    Payment,
    Room,
    RoomCategoryType,
)
from tests.test_support.model_fixtures import ScheduleBooking, ScheduleSlot

_clauses = importlib.import_module("pgdorm.query._clauses")
_ci = importlib.import_module("pgdorm.query._compile._compile_includes")
_cj = importlib.import_module("pgdorm.query._compile._compile_json")
_cjd = importlib.import_module("pgdorm.query._compile._compile_json")
_cjo = importlib.import_module("pgdorm.query._compile._compile_json_obj")
_csi = importlib.import_module("pgdorm.query._compile._compile_select_inc")
NestedIntoPlan = _clauses.NestedIntoPlan

pytestmark = pytest.mark.unit


class _AliasedGuestDto(BaseModel):
    guest_email: str = Field(alias="email")
    first_name: str


class _AliasedTransferDto(BaseModel):
    transfer_iban: str | None = Field(alias="iban")
    payment_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomBrief:
    room_id: int
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _PureContainer:
    dorm: Dormitory | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingWithContainer:
    booking_id: int
    box: _PureContainer | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _ChargeBrief:
    charge_id: int
    description: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingCustomOn:
    booking_id: int
    charges: list[_ChargeBrief]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ScheduleBookingDto:
    schedule_booking_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _ScheduleSlotDto:
    schedule_slot_id: int
    bookings: list[_ScheduleBookingDto]


def test_default_json_mode_is_server_on_all_executors() -> None:
    for cls in (pgd.Pool, pgt.ReadPool, pgd.Transaction, pgt.ReadTransaction, pgd.DualPool):
        for meth_name in ("json", "json_one", "json_one_or_none"):
            sig = inspect.signature(getattr(cls, meth_name))
            assert sig.parameters["mode"].default is JsonMode.SERVER


def test_json_object_chunking_discriminators_and_key_maps() -> None:
    # > 50 fields auto-chunks via jsonb_build_object(...) || ... ::json
    pairs = [(f"k{i}", f"_p._c{i}") for i in range(55)]
    chunked = _cjo.build_json_object_sql(pairs)
    assert "jsonb_build_object(" in chunked
    assert " || " in chunked
    assert chunked.endswith(")::json")

    # String discriminator literal escaping
    assert _cjo._format_disc_literal("it's") == "'it''s'"
    assert _cjo._format_disc_literal(3) == "3"

    # Pydantic Field(alias=...) key mapping vs non-Pydantic
    assert _cjo.model_json_key_map(_AliasedGuestDto) == {"email": "guest_email"}
    assert _cjo.model_json_key_map(_RoomBrief) == {}

    # Secret & STI detection with include_secrets toggle
    assert _cjo.table_has_secrets_or_sti(Payment, include_secrets=False) is True
    assert _cjo.table_has_secrets_or_sti(Payment, include_secrets=True) is True
    assert _cjo.table_has_secrets_or_sti(BankTransfer, include_secrets=False) is True
    assert _cjo.table_has_secrets_or_sti(BankTransfer, include_secrets=True) is False
    assert _cjo.table_has_secrets_or_sti(Dormitory, include_secrets=False) is False

    # Stub table with __pg_variants__ and no discriminator column falls back cleanly
    from pgdorm.model import TableInfo

    class _NoDiscTbl:
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"id": Room.room_id},
            variants={"a": object},
        )
        __pg_variants__: ClassVar[dict[object, type[object]]] = {"a": object}

    assert _cjo._find_disc_col_name(_NoDiscTbl) is None
    assert _cjo.render_table_json_obj(_NoDiscTbl, {"id": "_p._c0"}, include_secrets=False) == (
        "json_build_object('id', _p._c0)"
    )

    # Optional wrapper with empty presence indices returns obj_sql unchanged
    assert _cjo._wrap_optional_null("json_build_object()", "_p", ()) == "json_build_object()"


def test_flat_server_json_secrets_sti_aliases_and_dml_returning() -> None:
    # 1. Flat Select on STI table emits CASE over variants
    sti_sql = pgd.compile(pgd.select(Payment)).wrap_server_json(single=False).sql
    assert "CASE _pgdorm_j.payment_method_type_id" in sti_sql
    assert "'<redacted>'" in sti_sql

    # 2. Flat Select on Table with secret=True redacts by default and reveals with include_secrets
    bt_redacted = pgd.compile(pgd.select(BankTransfer)).wrap_server_json(single=True).sql
    assert "'<redacted>'" in bt_redacted
    bt_unredacted = (
        pgd.compile(pgd.select(BankTransfer))
        .wrap_server_json(single=True, include_secrets=True)
        .sql
    )
    assert "row_to_json(_pgdorm_j)" in bt_unredacted

    # 3. Flat Select with explicit columns + secret + aliased exprs + non-col expr
    exp_q = pgd.select(BankTransfer).columns(
        BankTransfer.payment_id,
        BankTransfer.iban.alias("secret_iban"),
        (BankTransfer.payment_id + 1).alias("next_id"),
        pgd.lit(1),
    )
    exp_sql = pgd.compile(exp_q).wrap_server_json(single=False).sql
    assert "'secret_iban', CASE WHEN _pgdorm_j.secret_iban IS NOT NULL THEN '<redacted>'" in exp_sql
    assert _cjo._resolve_proj_col(Dormitory.code.alias("c"), 0, {}) == ("c", None)

    # 4. Flat .into(PydanticDto) with Field(alias=...) remaps JSON output keys
    alias_q = pgd.select(Guest).into(_AliasedGuestDto)
    alias_sql = pgd.compile(alias_q).wrap_server_json(single=False).sql
    assert "'guest_email', _pgdorm_j.email" in alias_sql

    # Unwrapped flat model target (no FieldPostSpec) also hits _extract_flat_into_cls
    assert _cjo._extract_flat_into_cls(_AliasedGuestDto) is _AliasedGuestDto
    assert _cjo._extract_flat_into_cls(None) is None
    assert (
        _cjo.flat_obj_override(
            pgd.delete(Dormitory).where(Dormitory.dormitory_id == 1), include_secrets=False
        )
        is None
    )
    assert (
        _cjo.flat_obj_override(
            pgd.select(pgd.cte("c_x", pgd.select(Dormitory).columns(Dormitory.dormitory_id))),
            include_secrets=False,
        )
        is None
    )
    assert _cj._collect_used_names(pgd.select_expr(pgd.lit(1)), set()) == set()

    # 5. DML RETURNING Table with secret=True redacts in SQL
    from decimal import Decimal

    ins_bt_q = (
        pgd.insert(BankTransfer)
        .values(BankTransfer(booking_id=1, amount=Decimal("10.00"), iban="DE001"))
        .returning(BankTransfer)
    )
    ins_bt_sql = pgd.compile(ins_bt_q).wrap_server_json(single=True).sql
    assert "WITH _pgdorm_j AS (" in ins_bt_sql
    assert "'<redacted>'" in ins_bt_sql

    # DML RETURNING non-secret table stays row_to_json
    from datetime import date

    ins_dorm_sql = (
        pgd.compile(
            pgd.insert(Dormitory)
            .values(
                Dormitory(
                    code="X",
                    name="X",
                    city="L",
                    country="PT",
                    timezone="UTC",
                    opened_on=date(2026, 1, 1),
                )
            )
            .returning(Dormitory)
        )
        .wrap_server_json(single=False)
        .sql
    )
    assert "row_to_json(_pgdorm_j)" in ins_dorm_sql

    # WithQuery wrapping flat Select with secret=True
    c = pgd.cte("c_bt", pgd.select(BankTransfer).columns(BankTransfer.payment_id))
    wq = pgd.with_(c, query=pgd.select(BankTransfer))
    wq_sql = pgd.compile(wq).wrap_server_json(single=False).sql
    assert "'<redacted>'" in wq_sql


def test_nested_server_json_cte_with_cte_lateral_composite_on_and_aliases() -> None:
    # 1. Alias collision: table/CTE named _p forces _p_1
    p_alias = Dormitory.alias("_p")
    coll_q = (
        pgd.select(p_alias)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .into(_DormRoomsColl)
    )
    coll_sql = pgd.compile(coll_q).wrap_server_json(single=False).sql
    assert "WITH _p_1 AS MATERIALIZED (" in coll_sql
    assert _cj._pick_unique_alias("_p", {"_p", "_p_1"}) == "_p_2"

    # 2. WithQuery wrapping nested Select.include(...).into(...) + PreparedQuery bind
    c_dorm = pgd.cte("c_dorm", pgd.select(Dormitory).columns(Dormitory.dormitory_id))
    prep_nested = pgd.prepare(
        lambda min_id: pgd.with_(
            c_dorm,
            query=pgd.select(Dormitory)
            .where(Dormitory.dormitory_id >= min_id)
            .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
            .order_by(Dormitory.dormitory_id.asc())
            .into(_DormRoomsColl),
        )
    )
    bound_c = pgd.compile(prep_nested.bind(min_id=1)).wrap_server_json(single=True)
    assert "WITH c_dorm AS (" in bound_c.sql
    assert "_p AS MATERIALIZED (" in bound_c.sql
    assert "_c0 AS (" in bound_c.sql
    assert bound_c.params == (1,)
    assert "ORDER BY _p._c0 ASC" in bound_c.sql

    # 3. Composite FK equi-join include uses IN (SELECT DISTINCT ...)
    comp_q = (
        pgd.select(ScheduleSlot)
        .include(
            pgd.include(
                ScheduleBooking,
                alias="bookings",
                order_by=(ScheduleBooking.schedule_booking_id.asc(),),
            )
        )
        .allow_seq_scan(reason="composite FK unit compilation check")
        .into(_ScheduleSlotDto)
    )
    comp_sql = pgd.compile(comp_q).wrap_server_json(single=False).sql
    assert "IN (\n    SELECT DISTINCT _p." in comp_sql

    # 4. Custom on= include (no limit) + unprojected parent column + lateral join on parent
    lat_sub = pgd.lateral(
        pgd.select(Room).columns(Room.room_id).where(Room.dormitory_id == Booking.dormitory_id),
        alias="lat_r",
    )
    on_q = (
        pgd.select(Booking)
        .join_lateral(lat_sub, kind=LateralJoinKind.LEFT)
        .include(
            pgd.include(
                Charge,
                alias="charges",
                on=(Charge.booking_id == Booking.booking_id) & (Booking.dormitory_id > 0),
                order_by=(Charge.charge_id.asc(),),
            )
        )
        .into(_BookingCustomOn)
    )
    on_sql = pgd.compile(on_q).wrap_server_json(single=False).sql
    assert "CROSS JOIN LATERAL (" in on_sql
    assert "charge.booking_id = _p._c0" in on_sql
    assert "_p._c1 > $1" in on_sql
    # CLIENT include SQL also projects & remaps unprojected parent col in on=
    client_on_sql = pgd.compile(on_q).sql
    assert "_pgd_inc_base._c1 > $1" in client_on_sql

    # 5. Pure container optional DTO recurses into child presence_indices
    cont_q = pgd.select(Booking).left_join(Dormitory).into(_BookingWithContainer)
    cont_sql = pgd.compile(cont_q).wrap_server_json(single=False).sql
    assert "CASE WHEN (" in cont_sql

    # 6. remap_on_node & _collect_on_expr_col_refs recurse across ExprNode trees
    from pgdorm.model import ColNode, FuncNode

    lit_n = pgd.lit(1).node
    assert _ci.remap_on_node(lit_n, "_p", {}) is lit_n
    col_n = ColNode(table="booking", name="booking_id", pg_type="int8")
    assert _ci.remap_on_node(col_n, "_p", {("booking", "booking_id"): "_c0"}) == ColNode(
        table="_p", name="_c0", pg_type="int8"
    )
    fn_node = FuncNode(name="coalesce", args=(col_n, lit_n, col_n))
    remapped_fn = _ci.remap_on_node(fn_node, "_p", {("booking", "booking_id"): "_c0"})
    assert isinstance(remapped_fn, FuncNode)
    assert remapped_fn.args[0] == ColNode(table="_p", name="_c0", pg_type="int8")
    assert remapped_fn.args[2] == ColNode(table="_p", name="_c0", pg_type="int8")
    fn_same = FuncNode(name="coalesce", args=(lit_n,))
    assert _ci.remap_on_node(fn_same, "_p", {}) == fn_same
    collected_refs: list[tuple[str, str]] = []
    _csi._collect_on_expr_col_refs(fn_node, collected_refs)
    assert collected_refs == [("booking", "booking_id"), ("booking", "booking_id")]

    # 7. SELECT DISTINCT + .include(...) with unprojected parent PK uses lateral jsonb_agg CTE
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormCityRooms:
        city: str
        rooms: list[_RoomBrief]

    dist_q = (
        pgd.select(Dormitory)
        .distinct()
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .order_by(Dormitory.city.asc())
        .into(_DormCityRooms)
    )
    dist_sql = pgd.compile(dist_q).wrap_server_json(single=False).sql
    assert "SELECT DISTINCT dormitory.city AS _c0, _c0.items AS _i0" in dist_sql
    assert "jsonb_agg(" in dist_sql
    assert "ORDER BY _p._c0 ASC" in dist_sql

    # Distinct lateral with limit, offset, custom on=, and single=True
    dist_lim_q = (
        pgd.select(Dormitory)
        .distinct()
        .include(
            pgd.include(
                Room,
                alias="rooms",
                on=Room.dormitory_id == Dormitory.dormitory_id,
                order_by=(Room.room_id.asc(),),
                limit=2,
            )
        )
        .order_by(Dormitory.city.asc())
        .limit(5)
        .offset(1)
        .into(_DormCityRooms)
    )
    dist_lim_sql = pgd.compile(dist_lim_q).wrap_server_json(single=True).sql
    assert "LIMIT $1" in dist_lim_sql
    assert "OFFSET $3" in dist_lim_sql
    assert "ORDER BY dormitory.city ASC" in dist_lim_sql
    # Distinct lateral with non-ColBase explicit column & no order_by
    dist_no_ord = (
        pgd.select(Dormitory)
        .distinct()
        .columns(Dormitory.city.alias("city"))
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .limit(3, allow_unordered=True, reason="verify distinct lateral without order_by")
        .into(_DormCityRooms)
    )
    assert "LIMIT $1" in pgd.compile(dist_no_ord).wrap_server_json(single=False).sql
    assert _cjd._build_distinct_base_items(
        pgd.select(Dormitory).columns(Dormitory.city, pgd.lit(1))
    )
    aliased_q = pgd.select(Dormitory).columns(
        Dormitory.city.alias("c"), pgd.fn.lower(Dormitory.code)
    )
    assert _cjd._build_distinct_col_map(aliased_q) == {("@alias", "c"): "_c0"}
    assert (
        _csi._build_distinct_expr_map(aliased_q)[pgd.fn.lower(Dormitory.code).to_expr_node()]
        == "_c1"
    )

    # Distinct lateral with projected AliasedExpr / ExprBase ORDER BY preserves ORDER BY _p._c0
    lcity = pgd.fn.lower(Dormitory.city).alias("city")
    dist_aliased_ord = (
        pgd.select(Dormitory)
        .distinct()
        .columns(lcity)
        .order_by(lcity.desc())
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .into(_DormCityRooms)
    )
    dist_aliased_sql = pgd.compile(dist_aliased_ord).wrap_server_json(single=False).sql
    assert "ORDER BY _p._c0 DESC" in dist_aliased_sql
    dist_aliased_lim_sql = pgd.compile(dist_aliased_ord.limit(2)).wrap_server_json(single=False).sql
    assert "ORDER BY lower(dormitory.city) DESC\n  LIMIT $1" in dist_aliased_lim_sql
    assert "ORDER BY _p._c0 DESC" in dist_aliased_lim_sql

    raw_lcity = pgd.fn.lower(Dormitory.city)
    dist_expr_ord = (
        pgd.select(Dormitory)
        .distinct()
        .columns(lcity)
        .order_by(raw_lcity.asc())
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .into(_DormCityRooms)
    )
    assert "ORDER BY _p._c0 ASC" in pgd.compile(dist_expr_ord).wrap_server_json(single=False).sql
    # Distinct tail clauses when only offset_val is set (limit_val is None)
    dist_off_only = (
        pgd.select(Dormitory)
        .distinct()
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .offset(1)
        .into(_DormCityRooms)
    )
    assert "OFFSET $1" in pgd.compile(dist_off_only).wrap_server_json(single=False).sql
    # Distinct with include(on=...) where outer col IS projected stays on CTE path
    dist_on_proj = (
        pgd.select(Booking)
        .distinct()
        .include(
            pgd.include(
                Charge,
                alias="charges",
                on=Charge.booking_id == Booking.booking_id,
                order_by=(Charge.charge_id.asc(),),
            )
        )
        .into(_BookingCustomOn)
    )
    assert _csi._distinct_needs_lateral_fallback(dist_on_proj) is False
    assert _csi._outer_source_aliases(pgd.select_expr(pgd.lit(1))) == {}
    assert _cjo._select_source_table_map(pgd.select_expr(pgd.lit(1))) == {}

    # Non-Select WithQuery returns None from _unwrap_select_ast
    c_upd = pgd.cte("c_u", pgd.select(Dormitory).columns(Dormitory.dormitory_id))
    w_upd = pgd.with_(
        c_upd,
        query=pgd.update(Dormitory)
        .set(name="Z")
        .where(Dormitory.dormitory_id == 1)
        .returning(Dormitory.dormitory_id),
    )
    assert _cj._unwrap_select_ast(w_upd) is None

    # NestedIntoPlan direct helper coverage with TypeTable & optional container
    empty_plan = NestedIntoPlan(
        model_cls=_PureContainer,
        is_table=False,
        optional=True,
        presence_indices=(),
        scalars=(),
        children=(),
    )
    assert _cjo._collect_plan_presence_indices(empty_plan) == ()

    # RoomCategoryType TypeTable single rendering via col_ref_map
    assert (
        _cjo.render_table_json_obj(
            RoomCategoryType, {"room_category_type_id": "_p._c0"}, include_secrets=False
        )
        == "_p._c0"
    )

    # Single-key include uses = ANY (...) rather than composite-key IN (SELECT DISTINCT ...)
    single_inc_sql = (
        pgd.compile(
            pgd.select(Dormitory)
            .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
            .into(_DormRoomsColl)
        )
        .wrap_server_json(single=False)
        .sql
    )
    assert "= ANY (" in single_inc_sql
    assert "SELECT DISTINCT" not in single_inc_sql

    # NestedScalarSlot with col_index == len(explicit_cols) safely defaults src_col to None
    scalar_slot_cls = _clauses.NestedScalarSlot
    oob_plan = NestedIntoPlan(
        model_cls=_RoomBrief,
        is_table=False,
        optional=False,
        presence_indices=(0,),
        scalars=(scalar_slot_cls(field_name="room_id", col_index=0),),
        children=(),
    )
    oob_sql = _cjo.render_nested_plan_json(oob_plan, "_p", {}, (), include_secrets=False)
    assert "'room_id'" in oob_sql
    assert "_p._c0" in oob_sql


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormRoomsColl:
    dormitory_id: int
    rooms: list[_RoomBrief]


def test_server_json_returning_secrets_aliases_write_with_and_sanitized_op_tag() -> None:
    from pgdorm.query import Returning

    # 1. Explicit RETURNING redacts secret=True (incl. OLD/NEW refs & aliases) and honors .into()
    upd_ret_sec = (
        pgd.update(BankTransfer)
        .set(iban="DE999")
        .where(BankTransfer.payment_id == 1)
        .returning(
            BankTransfer.payment_id,
            BankTransfer.iban,
            pgd.old(BankTransfer.iban).alias("prev_iban"),
            pgd.fn.merge_action(),
        )
    )
    sec_json = pgd.compile(upd_ret_sec).wrap_server_json(single=True).sql
    assert "'iban', CASE WHEN _pgdorm_j.iban IS NOT NULL THEN '<redacted>'" in sec_json
    assert "'prev_iban', CASE WHEN _pgdorm_j.prev_iban IS NOT NULL THEN '<redacted>'" in sec_json
    assert "'merge_action', _pgdorm_j.\"merge_action\"" in sec_json

    # Explicit RETURNING with .into(PydanticDto) remaps validation_alias keys and redacts secrets
    upd_ret_dto = (
        pgd.update(BankTransfer)
        .set(iban="DE999")
        .where(BankTransfer.payment_id == 1)
        .returning(BankTransfer.payment_id, BankTransfer.iban)
        .into(_AliasedTransferDto)
    )
    dto_json = pgd.compile(upd_ret_dto).wrap_server_json(single=True).sql
    assert "'transfer_iban', CASE WHEN _pgdorm_j.iban IS NOT NULL THEN '<redacted>'" in dto_json
    dto_unred = pgd.compile(upd_ret_dto).wrap_server_json(single=True, include_secrets=True).sql
    assert "'transfer_iban', _pgdorm_j.iban" in dto_unred
    assert "'<redacted>'" not in dto_unred

    # Returning wrapping a non-table Executable hits empty source-table fallback safely
    fake_ret = Returning(stmt=pgd.select(Room), returning_items=(Room.room_id,))
    assert _cjo._returning_source_table_map(fake_ret) == {}

    # Table-typed include child and TypeTable nested plan node render cleanly
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormFullRooms:
        dormitory_id: int
        rooms: list[Room]

    tbl_inc_sql = (
        pgd.compile(
            pgd.select(Dormitory)
            .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
            .into(_DormFullRooms)
        )
        .wrap_server_json(single=False)
        .sql
    )
    assert "json_build_object('room_id'" in tbl_inc_sql

    tt_plan = NestedIntoPlan(
        model_cls=RoomCategoryType,
        is_table=True,
        optional=False,
        presence_indices=(0,),
        scalars=(_clauses.NestedScalarSlot(field_name="room_category_type_id", col_index=0),),
        children=(),
    )
    assert _cjo.render_nested_plan_json(tt_plan, "_p", {}, (), include_secrets=False) == "_p._c0"

    # 2. WriteWithQuery lifts _pgdorm_j into the top-level WITH clause (avoiding PG 0A000)
    w_cte = pgd.cte(
        "w",
        pgd.update(Room).set(floor=2).where(Room.room_id == 1).returning(Room.room_id),
    )
    wwq_sel = pgd.with_(w_cte, query=pgd.select(w_cte).columns(w_cte.col("room_id")))
    wwq_arr = pgd.compile(wwq_sel).wrap_server_json(single=False)
    assert wwq_arr.sql.startswith("WITH w AS (")
    assert "),\n_pgdorm_j AS (\n  SELECT room_id\n  FROM w\n)" in wwq_arr.sql
    assert "FROM (\n  WITH " not in wwq_arr.sql
    assert "SELECT coalesce(json_agg(row_to_json(_pgdorm_j)), '[]'::json)\nFROM _pgdorm_j" in (
        wwq_arr.sql
    )

    wwq_one = pgd.compile(wwq_sel).wrap_server_json(single=True)
    assert "SELECT row_to_json(_pgdorm_j)\nFROM _pgdorm_j" in wwq_one.sql

    # WriteWithQuery + Select.include(...) routes through nested JSON compiler (no raw _c0/_a0)
    u_cte = pgd.cte(
        "upd_d",
        pgd.update(Dormitory)
        .set(name="Savanna")
        .where(Dormitory.dormitory_id == 1)
        .returning(Dormitory.dormitory_id),
    )
    ww_inc = pgd.with_(
        u_cte,
        query=pgd.select(Dormitory)
        .where(
            pgd.in_subquery(
                Dormitory.dormitory_id, pgd.select(u_cte).columns(u_cte.col("dormitory_id"))
            )
        )
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .into(_DormFullRooms),
    )
    ww_inc_sql = pgd.compile(ww_inc).wrap_server_json(single=False).sql
    assert ww_inc_sql.startswith("WITH upd_d AS (")
    assert "json_build_object('dormitory_id', _p._c0, 'rooms'" in ww_inc_sql
    assert "row_to_json(_pgdorm_j)" not in ww_inc_sql
    assert "array_agg(" not in ww_inc_sql

    # Nested WriteWithQuery (outer read CTE + inner WriteWithQuery) flattens cleanly
    r_cte = pgd.cte("r_rooms", pgd.select(Room).columns(Room.room_id))
    nested_wwq = pgd.with_(
        r_cte,
        query=pgd.with_(w_cte, query=pgd.select(w_cte).columns(w_cte.col("room_id"))),
    )
    nested_wwq_sql = pgd.compile(nested_wwq).wrap_server_json(single=False).sql
    assert nested_wwq_sql.startswith("WITH r_rooms AS (")
    assert "w AS (" in nested_wwq_sql
    assert "_pgdorm_j AS (\n  SELECT room_id\n  FROM w\n)" in nested_wwq_sql

    # WriteWithQuery wrapping a non-RETURNING DML is rejected eagerly
    wwq_bad = pgd.with_(
        pgd.cte("c", pgd.select(Room).columns(Room.room_id)),
        query=pgd.delete(Room).where(Room.room_id == 1),
    )
    with pytest.raises(
        pgd.errors.QueryBuildError, match="requires a SELECT query or DML with returning"
    ):
        pgd.compile(wwq_bad).wrap_server_json(single=False)

    # 3. Sanitized op_tag (containing /* or whitespace) relocates cleanly outside _pgdorm_j
    tagged_q = pgd.compile(pgd.select(Room).tag("bad/*tag")).wrap_server_json(single=False)
    assert tagged_q.op_tag == "bad_tag"
    assert tagged_q.sql.endswith("\n) AS _pgdorm_j\n/* op:bad_tag */")

    # 4. Prepared WriteWithQuery preserves bound params through _wrap_write_with_server_json
    def _mk_prep_wwq(rid: int) -> pgd.typing.Executable[object]:
        wc = pgd.cte(
            "w_upd",
            pgd.update(Room).set(floor=2).where(Room.room_id == rid).returning(Room.room_id),
        )
        return pgd.with_(wc, query=pgd.select(wc).columns(wc.col("room_id")))

    prep_wwq = pgd.prepare(_mk_prep_wwq)
    bound_wwq = pgd.compile(prep_wwq.bind(rid=7)).wrap_server_json(single=False)
    assert bound_wwq.params == (2, 7)
    assert "WITH w_upd AS (" in bound_wwq.sql
    assert "_pgdorm_j AS (" in bound_wwq.sql

    # 5. build_json_object_sql auto-chunks > 50 pairs via jsonb_build_object concatenation
    many_pairs = [(f"k{i}", f"_p.c{i}") for i in range(55)]
    chunked_sql = _cjo.build_json_object_sql(many_pairs)
    assert chunked_sql.startswith("(jsonb_build_object(")
    assert chunked_sql.endswith(")::json")
    assert " || jsonb_build_object(" in chunked_sql
    assert "'k0', _p.c0" in chunked_sql
    assert "'k49', _p.c49" in chunked_sql
    assert "'k50', _p.c50" in chunked_sql
    assert "'k54', _p.c54" in chunked_sql

    # 6. DML RETURNING with aliased secret column redacts via _returning_source_table_map
    from decimal import Decimal

    ins_alias_secret = (
        pgd.insert(BankTransfer)
        .values(BankTransfer(booking_id=1, amount=Decimal("10.00"), iban="DE001"))
        .returning(BankTransfer.payment_id, BankTransfer.iban.alias("masked_iban"))
    )
    ins_alias_sql = pgd.compile(ins_alias_secret).wrap_server_json(single=True).sql
    assert (
        "'masked_iban', CASE WHEN _pgdorm_j.masked_iban IS NOT NULL THEN '<redacted>'"
        in ins_alias_sql
    )
