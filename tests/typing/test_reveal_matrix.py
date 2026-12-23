from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple, assert_type

from pydantic import BaseModel

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    BookingStatusType,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Payment,
    Room,
    RoomAssignment,
    Task,
)


@dataclass(frozen=True, slots=True)
class GuestCard:
    guest_id: int
    first_name: str


def check_positive_type_reveals(
    pool: pg.Pool,
    read_pool: pgt.ReadPool,
    tx: pg.Transaction,
    rtx: pgt.ReadTransaction,
) -> None:
    _ = (pool, read_pool, tx, rtx)

    # Entity select, typed tuple projection, and `.into(...)` row model
    q_all = pg.select(Guest)
    assert_type(q_all, pgt.Select[Guest])

    q_cols = pg.select(Guest).columns(Guest.guest_id, Guest.first_name)
    assert_type(q_cols, pgt.Select[tuple[int, str]])

    q_card = pg.select(Guest).into(GuestCard)
    assert_type(q_card, pgt.Select[GuestCard])

    # Expressions, named params, and type-checked Col.to(...)
    pred = Guest.guest_id == 1
    assert_type(pred, pg.Expr[bool])
    assert_type(DoorEvent.granted & pred, pg.Expr[bool])
    assert_type(pred & DoorEvent.granted, pg.Expr[bool])
    assert_type(DoorEvent.granted | pred, pg.Expr[bool])
    assert_type(pred | DoorEvent.granted, pg.Expr[bool])
    assert_type(Guest.reinforced_floor & Guest.extra_peanuts, pg.Expr[bool])
    assert_type(Guest.reinforced_floor | Guest.extra_peanuts, pg.Expr[bool])
    assert_type(~DoorEvent.granted, pg.Expr[bool])
    assert_type(pg.and_(DoorEvent.granted, pred), pg.Expr[bool])
    assert_type(pg.or_(DoorEvent.granted, Guest.reinforced_floor), pg.Expr[bool])
    assert_type(pg.Range(date(2026, 3, 1), date(2026, 3, 5)), pg.Range[date])

    p_gid = pg.param("gid", int)
    assert_type(p_gid, pgt.ParamRef[int])

    # PEP 747 TypeForm: unions and generics preserve exact ParamRef[T] static types
    p_opt = pg.param("maybe_id", int | None)
    assert_type(p_opt, pgt.ParamRef[int | None])

    p_tags = pg.param("tags", list[str])
    assert_type(p_tags, pgt.ParamRef[list[str]])

    assign = Guest.first_name.to("Kofi")
    assert_type(assign, pgt.Assign[Guest])
    _assign_compat: pgt.Assign = assign
    _ = _assign_compat

    # SetOps and CTEs
    q_union = pg.union(q_all, q_all)
    assert_type(q_union, pgt.SetOp[Guest])

    c = pg.cte("active_guests", q_all)
    q_with = pg.with_(c, query=q_all)
    assert_type(q_with, pgt.WithQuery[Guest])

    # Prepared queries preserve read/write distinction
    pq_read = pg.prepare(pg.select(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_read, pgt.ReadPreparedQuery[Guest])
    assert_type(pq_read.bind(1), pgt.ReadBoundQuery[Guest])

    pq_write = pg.prepare(pg.delete(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_write, pgt.PreparedQuery[Guest])
    assert_type(pq_write.bind(1), pgt.BoundQuery[Guest])

    # DML RETURNING overloads & PG 18 OLD/NEW
    g_row = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    ins_row = pg.insert(Guest).values(g_row).returning(Guest)
    assert_type(ins_row, pgt.Returning[Guest])

    ins_cols = pg.insert(Guest).values(g_row).returning(Guest.guest_id, Guest.first_name)
    assert_type(ins_cols, pgt.Returning[tuple[int, str]])

    upd_diff = (
        pg.update(Guest)
        .set(Guest.first_name.to("Kofi II"))
        .where(Guest.guest_id == 1)
        .returning(pg.old(Guest.first_name), pg.new(Guest.first_name))
    )
    assert_type(upd_diff, pgt.Returning[tuple[str, str]])

    # Create / Patch DTOs
    c_dto = pg.Create(Guest, first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    assert_type(c_dto, pg.Create[Guest])

    p_dto = pg.Patch(Guest).set(Guest.first_name, "Kofi III")
    assert_type(p_dto, pg.Patch[Guest])

    assert_type(pg.select(Room), pgt.Select[Room])
    assert_type(pg.select(Payment), pgt.Select[Payment])

    @dataclass(frozen=True, slots=True)
    class _NestedPaymentCard:
        payment_id: int
        guest: GuestCard

    q_nested = pg.select(Payment).join(Guest).into(_NestedPaymentCard)
    assert_type(q_nested, pgt.Select[_NestedPaymentCard])

    # Nested pg.Table / TypeTable / repeated Table.alias(...) inside BaseModel/dataclass/NamedTuple
    class _ExtraCompanion(NamedTuple):
        companion: Guest | None

    @dataclass(frozen=True, slots=True)
    class _PartyGroup:
        lead: Guest
        extra: _ExtraCompanion

    class _BookingDetailModel(BaseModel):
        booking: Booking
        dormitory: Dormitory
        party: _PartyGroup
        room: Room | None
        status: BookingStatusType

    lead_tbl = Guest.alias("lead")
    comp_tbl = Guest.alias("companion")
    q_nested_tables = (
        pg.select(Booking)
        .join(Dormitory)
        .join(BookingStatusType)
        .join(lead_tbl, via=Booking.primary_guest_id)
        .left_join(BookingGuest, via=BookingGuest.booking_id)
        .left_join(comp_tbl, via=BookingGuest.guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .into(_BookingDetailModel)
    )
    assert_type(q_nested_tables, pgt.Select[_BookingDetailModel])

    # Returning.into(Model) preserves Returning[Model] across INSERT, UPDATE, DELETE, MERGE
    ins_into_tbl = pg.insert(Guest).values(g_row).returning(Guest).into(GuestCard)
    assert_type(ins_into_tbl, pgt.Returning[GuestCard])
    ins_into_cols = (
        pg.insert(Guest).values(g_row).returning(Guest.guest_id, Guest.first_name).into(GuestCard)
    )
    assert_type(ins_into_cols, pgt.Returning[GuestCard])
    upd_into = (
        pg.update(Guest)
        .set(Guest.first_name.to("Kofi III"))
        .where(Guest.guest_id == 1)
        .returning(Guest)
        .into(GuestCard)
    )
    assert_type(upd_into, pgt.Returning[GuestCard])
    del_into = pg.delete(Guest).where(Guest.guest_id == 1).returning(Guest).into(GuestCard)
    assert_type(del_into, pgt.Returning[GuestCard])
    mrg_into = (
        pg.merge(Guest)
        .using_rows([g_row])
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .returning(Guest)
        .into(GuestCard)
    )
    assert_type(mrg_into, pgt.Returning[GuestCard])

    async def _check_async_into_exec() -> None:
        assert_type(await pool.all(q_nested_tables), list[_BookingDetailModel])
        assert_type(await pool.one(q_nested_tables), _BookingDetailModel)
        assert_type(await pool.one_or_none(q_nested_tables), _BookingDetailModel | None)
        assert_type(await pool.one(ins_into_tbl), GuestCard)
        assert_type(await pool.all(ins_into_tbl), list[GuestCard])
        assert_type(await pool.one_or_none(upd_into), GuestCard | None)
        assert_type(await pool.one(del_into), GuestCard)
        assert_type(await pool.all(mrg_into), list[GuestCard])

    _ = _check_async_into_exec

    # 8-column typed Select.columns(...)
    q_five = pg.select(Guest).columns(
        Guest.guest_id, Guest.first_name, Guest.last_name, Guest.email, Guest.peanut_points
    )
    assert_type(q_five, pgt.Select[tuple[int, str, str, str, int]])

    q_eight = pg.select(Guest).columns(
        Guest.guest_id,
        Guest.first_name,
        Guest.last_name,
        Guest.email,
        Guest.peanut_points,
        Guest.guest_id,
        Guest.first_name,
        Guest.last_name,
    )
    assert_type(q_eight, pgt.Select[tuple[int, str, str, str, int, int, str, str]])

    # Mixed-type & nullable arithmetic / temporal arithmetic / comparisons
    total_pts = pg.sum(Guest.peanut_points)
    assert_type(total_pts, pg.Expr[int | Decimal | None])
    assert_type(Guest.peanut_points + total_pts, pg.Expr[int | Decimal | None])
    assert_type(total_pts + 5, pg.Expr[int | Decimal | None])

    dec_col: pg.Expr[Decimal] = pg.lit(Decimal("10.00"))
    dec_opt: pg.Expr[Decimal | None] = pg.sum(dec_col)
    assert_type(dec_col > 0, pg.Expr[bool])
    assert_type(Guest.peanut_points * dec_col, pg.Expr[Decimal])
    assert_type(dec_col / (dec_opt / Decimal(3) - dec_col), pg.Expr[Decimal | None])

    dt_col: pg.Expr[datetime] = pg.lit(datetime(2026, 1, 1))
    assert_type(dt_col + Guest.peanut_points * pg.lit(timedelta(minutes=30)), pg.Expr[datetime])
    assert_type(dt_col - dt_col, pg.Expr[timedelta])
    d_col: pg.Expr[date] = pg.lit(date(2026, 1, 1))
    assert_type(d_col + 5, pg.Expr[date])
    assert_type(d_col - d_col, pg.Expr[int])
    td_col: pg.Expr[timedelta] = pg.lit(timedelta(hours=1))
    assert_type(td_col * 2, pg.Expr[timedelta])
    assert_type(2 * td_col, pg.Expr[timedelta])

    # Unary negation preserves numeric/interval & nullable types
    assert_type(-Guest.peanut_points, pg.Expr[int])
    assert_type(-DoorEvent.weight_kg, pg.Expr[float])
    assert_type(-DoorEvent.tariff_eur, pg.Expr[Decimal])
    assert_type(-td_col, pg.Expr[timedelta])
    opt_int: pg.Expr[int | None] = pg.min(Guest.peanut_points)
    opt_float: pg.Expr[float | None] = pg.min(DoorEvent.weight_kg)
    opt_td: pg.Expr[timedelta | None] = pg.nullif(td_col, timedelta(0))
    assert_type(-opt_int, pg.Expr[int | None])
    assert_type(-opt_float, pg.Expr[float | None])
    assert_type(-dec_opt, pg.Expr[Decimal | None])
    assert_type(-opt_td, pg.Expr[timedelta | None])

    # Floor division (// and reversed //) preserves int / Decimal / float & nullable types
    assert_type(Guest.peanut_points // 2, pg.Expr[int])
    assert_type(7 // Guest.peanut_points, pg.Expr[int])
    assert_type(opt_int // 2, pg.Expr[int | None])
    assert_type(Guest.peanut_points // opt_int, pg.Expr[int | None])
    assert_type(7 // opt_int, pg.Expr[int | None])
    assert_type(dec_col // 2, pg.Expr[Decimal])
    assert_type(dec_col // dec_col, pg.Expr[Decimal])
    assert_type(dec_opt // 2, pg.Expr[Decimal | None])
    assert_type(Guest.peanut_points // dec_col, pg.Expr[Decimal])
    assert_type(Decimal(10) // Guest.peanut_points, pg.Expr[Decimal])
    assert_type(DoorEvent.weight_kg // 2, pg.Expr[float])
    assert_type(opt_float // 2, pg.Expr[float | None])
    assert_type(Guest.peanut_points // 2.0, pg.Expr[float])
    assert_type(10.0 // Guest.peanut_points, pg.Expr[float])
    assert_type(total_pts // 2, pg.Expr[int | Decimal | None])
    assert_type(10 // total_pts, pg.Expr[int | Decimal | None])

    # RANGE BETWEEN timedelta / Decimal / float window frames
    _f_td = pg.range_between(
        (timedelta(minutes=5), pg.enums.FrameOffsetDir.PRECEDING),
        pg.enums.FrameBoundKind.CURRENT_ROW,
    )
    assert_type(_f_td, pgt.WindowFrame)

    # INSERT ... SELECT & multi-column join_cte
    ins_sel = pg.insert(Guest).from_select(
        pg.select(Guest).columns(Guest.first_name, Guest.last_name, Guest.email),
        columns=[Guest.first_name, Guest.last_name, Guest.email],
    )
    assert_type(ins_sel, pgt.InsertFromSelect[Guest])
    assert_type(ins_sel.returning(Guest), pgt.Returning[Guest])

    c_pair = pg.cte("g_pair", pg.select(Guest).columns(Guest.guest_id, Guest.email))
    q_cte_multi = pg.select(Guest).join_cte(
        c_pair, on=[(Guest.guest_id, c_pair[Guest.guest_id]), (Guest.email, "email")]
    )
    assert_type(q_cte_multi, pgt.Select[Guest])

    # FTS, whole-row, json_object
    vec = pg.to_tsvector(Guest.first_name, config="english")
    q_ts = pg.websearch_to_tsquery("kofi", config="english")
    assert_type(vec.ts_match(q_ts), pg.Expr[bool])
    assert_type(pg.ts_rank(vec, q_ts), pg.Expr[float])
    assert_type(pg.row_to_json(Guest), pg.Expr[pgt.JsonObject])
    assert_type(pg.json_object(id=Guest.guest_id, name=Guest.first_name), pg.Expr[pgt.JsonObject])

    # Multi-table DML, writable CTEs, lateral, combinators, funcs, and operators
    w_cte = pg.cte("del_g", pg.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id))
    assert_type(w_cte, pgt.WriteCte)
    assert_type(pg.with_(w_cte, query=pg.select(Guest)), pgt.WriteWithQuery[Guest])
    assert_type(pg.with_(c_pair, query=pg.select(Guest)), pgt.WithQuery[Guest])
    assert_type(pg.update(Guest).set(first_name="x").from_(c_pair), pgt.Update[Guest])
    assert_type(pg.delete(Guest).using(c_pair), pgt.Delete[Guest])

    lat = pg.lateral(pg.select(Guest).columns(Guest.guest_id), alias="lg")
    assert_type(lat, pgt.LateralSubquery)
    assert_type(lat[Guest.guest_id], pg.model.NamedExpr[int])
    assert_type(pg.select(Guest).join_lateral(lat), pgt.Select[Guest])
    assert_type(pg.select(Guest).pipe(lambda q: q.limit(5)), pgt.Select[Guest])

    opt_pred: pg.Expr[bool] | None = None
    assert_type(pg.and_(Guest.guest_id == 1, opt_pred), pg.Expr[bool])
    assert_type(pg.and_(opt_pred, opt_pred), pg.Expr[bool] | None)
    assert_type(pg.or_(Guest.guest_id == 1, opt_pred), pg.Expr[bool])
    assert_type(pg.or_(opt_pred), pg.Expr[bool] | None)
    assert_type(pg.select(Guest).where(opt_pred), pgt.Select[Guest])
    assert_type(pg.select(Guest).where(opt_pred, Guest.guest_id == 1), pgt.Select[Guest])
    opt_name: str | None = "Kalahari" if bool(opt_pred) else None
    assert_type(
        pg.select(Guest)
        .apply_if(opt_name, lambda q, n: q.where(Guest.last_name == n))
        .when(True, lambda q: q.limit(10)),
        pgt.Select[Guest],
    )
    assert_type(
        pg.select(Guest).order_by(Guest.last_name.desc(), Guest.guest_id.asc()).seek_after("A", 1),
        pgt.Select[Guest],
    )
    assert_type(
        pg.select(Guest).order_by(Guest.guest_id.asc()).seek_before(10),
        pgt.Select[Guest],
    )

    class _PaymentMini(BaseModel):
        payment_id: int
        amount: Decimal

    class _BookingIncluded(BaseModel):
        booking_id: int
        payments: list[Payment]
        payment_dtos: list[_PaymentMini]
        companions: tuple[Guest, ...]

    q_inc = (
        pg.select(Booking)
        .include(Payment, alias="payments", order_by=Payment.payment_id.asc(), limit=5)
        .include(Payment, alias="payment_dtos")
        .include(Guest, through=BookingGuest, alias="companions")
    )
    assert_type(q_inc, pgt.Select[Booking])
    assert_type(q_inc.into(_BookingIncluded), pgt.Select[_BookingIncluded])
    assert_type(pg.count(filter=Guest.peanut_points > 0), pg.Expr[int])
    assert_type(
        pg.sum(Guest.peanut_points, filter=Guest.peanut_points > 0), pg.Expr[int | Decimal | None]
    )
    assert_type(
        pg.avg(Guest.peanut_points, filter=Guest.peanut_points > 0), pg.Expr[Decimal | None]
    )
    assert_type(pg.min(Guest.peanut_points, filter=Guest.peanut_points > 0), pg.Expr[int | None])
    assert_type(pg.max(Guest.peanut_points, filter=Guest.peanut_points > 0), pg.Expr[int | None])
    pipe_h: pgt.PipeHandle[Guest] = pgt.PipeHandle()
    assert_type(pipe_h.one_or_none(), Guest | None)

    assert_type(pg.coalesce(Guest.first_name, "anon"), pg.Expr[str])
    assert_type(pg.nullif(Guest.first_name, ""), pg.Expr[str | None])
    assert_type(pg.greatest(Guest.peanut_points, 0), pg.Expr[int])
    assert_type(pg.least(Guest.peanut_points, 100), pg.Expr[int])
    assert_type(pg.string_agg(Guest.first_name, ","), pg.Expr[str | None])
    assert_type(pg.array_agg(Guest.guest_id), pg.Expr[list[int] | None])
    assert_type(pg.bool_and(Guest.peanut_points > 0), pg.Expr[bool | None])
    assert_type(pg.bool_or(Guest.peanut_points > 0), pg.Expr[bool | None])
    assert_type(pg.percentile_cont(0.5, order_by=Guest.peanut_points), pg.Expr[float | None])
    assert_type(Guest.first_name.not_ilike("%a%"), pg.Expr[bool])
    assert_type(Guest.first_name.regex("^a"), pg.Expr[bool])
    assert_type(pg.constraint_name(Guest, Guest.email), str)
    assert_type(pg.index_name(Guest, Guest.last_name, Guest.guest_id), str)
    reg_a = pg.Registry(Guest)
    reg_b = pg.Registry(Booking)
    assert_type(reg_a | reg_b, pg.Registry)
    assert_type(reg_a + Booking, pg.Registry)
    assert_type(reg_a.replace(Guest), pg.Registry)
    assert_type(reg_a.to_svg_erd(focus=(Guest,)), str)
    assert_type(pg.to_svg_erd(reg_a, Booking, focus=(Guest,)), str)
    cfg = pg.PoolConfig(acquire_timeout=15.0, prepare_threshold=2, application_name="dorm")
    assert_type(cfg, pg.PoolConfig)

    # Typed settings, unified subquery, row/DTO insert/update, casts, fold, ordering, STI Assign
    tenant_setting = pg.setting("app.tenant_id", int)
    assert_type(tenant_setting.current(), pg.Expr[int | None])
    assert_type(tenant_setting.current(missing_ok=False), pg.Expr[int | None])
    assert_type(tenant_setting.current(missing_ok=False, empty_as_null=False), pg.Expr[int])
    assert_type(tenant_setting.encode(42), str)

    sub_q = pg.select(Guest).columns(Guest.peanut_points).limit(1)
    assert_type(pg.subquery(sub_q), pg.Expr[int | None])

    assert_type(pg.insert(g_row), pgt.Insert[Guest])
    assert_type(
        pg.insert(pg.Create(Guest, first_name="Kofi", last_name="Dumbo", email="kofi@dorm.test")),
        pgt.Insert[Guest],
    )
    assert_type(
        pg.update(pg.Patch(Guest, first_name="Amina")).where(Guest.guest_id == 1),
        pgt.Update[Guest],
    )
    assert_type(Guest.peanut_points.cast(Decimal), pg.Expr[Decimal])
    assert_type(pg.cast(42, str), pg.Expr[str])

    def _add_min_points(q: pgt.Select[Guest], v: int) -> pgt.Select[Guest]:
        return q.where(Guest.peanut_points >= v)

    assert_type(pg.select(Guest).fold((1, 2), _add_min_points), pgt.Select[Guest])
    assert_type(
        pg.select(Guest)
        .group_by(Guest.loyalty_tier_type_id)
        .having(None, pg.count() > 0)
        .columns(Guest.loyalty_tier_type_id),
        pgt.Select[tuple[LoyaltyTierType]],
    )
    assert_type(
        pg.row_number().over(partition_by=Guest.loyalty_tier_type_id, order_by=Guest.peanut_points),
        pg.Expr[int],
    )
    assert_type(
        pg.array_agg(Guest.guest_id, order_by=Guest.guest_id),
        pg.Expr[list[int] | None],
    )
    assert_type(
        pg.string_agg(Guest.first_name, ",", order_by=Guest.first_name),
        pg.Expr[str | None],
    )
    assert_type(
        pg.insert(Guest)
        .values(g_row)
        .on_conflict_do_update(Guest.email, assignments=Guest.first_name.to("Kofi")),
        pgt.Insert[Guest],
    )
    assert_type(
        pg.update(CleaningTask)
        .set(Task.summary.to("Mop hallway"), CleaningTask.extra_towels.to(4))
        .where(Task.task_id == 1),
        pgt.Update[CleaningTask],
    )
    assert_type(Room.amenities.array_append("spa"), pg.Expr[list[str]])
    assert_type(Room.amenities.array_prepend("featured"), pg.Expr[list[str]])
    assert_type(Room.amenities.array_cat(["wifi", "ramp"]), pg.Expr[list[str]])
    assert_type(Room.amenities.array_remove("old"), pg.Expr[list[str]])
    assert_type(Room.amenities.array_replace("old", "new"), pg.Expr[list[str]])
    opt_names = pg.array_agg(Guest.first_name)
    assert_type(opt_names.array_append("Kofi"), pg.Expr[list[str]])
    assert_type(opt_names.array_prepend("Kofi"), pg.Expr[list[str]])
    assert_type(opt_names.array_cat(["Kofi"]), pg.Expr[list[str]])
    assert_type(opt_names.array_cat(opt_names), pg.Expr[list[str] | None])
    assert_type(Room.amenities.array_cat(opt_names), pg.Expr[list[str]])
    assert_type(opt_names.array_remove("Kofi"), pg.Expr[list[str] | None])
    assert_type(opt_names.array_replace("Kofi", "Amina"), pg.Expr[list[str] | None])
    assert_type(pg.concat_template(t"{Guest.first_name} {Guest.last_name}"), pg.Expr[str])
    assert_type(Guest.email.like_template(t"{'kofi'}%"), pg.Expr[bool])
    assert_type(Guest.email.ilike_template(t"%{'dorm'}%"), pg.Expr[bool])
    assert_type(Guest.phone.like_template(t"{'351'}%"), pg.Expr[bool])


def test_typing_reveal_matrix_compiles_cleanly() -> None:
    q = pg.select(Guest).into(GuestCard)
    assert "guest_id" in pg.compile(q).sql
