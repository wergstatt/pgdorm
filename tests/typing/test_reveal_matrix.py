from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple, assert_type

from pydantic import BaseModel

import pgdorm as pgd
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
    pool: pgd.Pool,
    read_pool: pgt.ReadPool,
    tx: pgd.Transaction,
    rtx: pgt.ReadTransaction,
) -> None:
    _ = (pool, read_pool, tx, rtx)

    # Entity select, typed tuple projection, and `.into(...)` row model
    q_all = pgd.select(Guest)
    assert_type(q_all, pgt.Select[Guest])

    q_cols = pgd.select(Guest).columns(Guest.guest_id, Guest.first_name)
    assert_type(q_cols, pgt.Select[tuple[int, str]])

    q_card = pgd.select(Guest).into(GuestCard)
    assert_type(q_card, pgt.Select[GuestCard])

    # Expressions, named params, and type-checked Col.to(...)
    pred = Guest.guest_id == 1
    assert_type(pred, pgd.Expr[bool])
    assert_type(DoorEvent.granted & pred, pgd.Expr[bool])
    assert_type(pred & DoorEvent.granted, pgd.Expr[bool])
    assert_type(DoorEvent.granted | pred, pgd.Expr[bool])
    assert_type(pred | DoorEvent.granted, pgd.Expr[bool])
    assert_type(Guest.reinforced_floor & Guest.extra_peanuts, pgd.Expr[bool])
    assert_type(Guest.reinforced_floor | Guest.extra_peanuts, pgd.Expr[bool])
    assert_type(~DoorEvent.granted, pgd.Expr[bool])
    assert_type(pgd.and_(DoorEvent.granted, pred), pgd.Expr[bool])
    assert_type(pgd.or_(DoorEvent.granted, Guest.reinforced_floor), pgd.Expr[bool])
    assert_type(pgd.types.Range(date(2026, 3, 1), date(2026, 3, 5)), pgd.types.Range[date])

    p_gid = pgd.param("gid", int)
    assert_type(p_gid, pgt.ParamRef[int])

    # PEP 747 TypeForm: unions and generics preserve exact ParamRef[T] static types
    p_opt = pgd.param("maybe_id", int | None)
    assert_type(p_opt, pgt.ParamRef[int | None])

    p_tags = pgd.param("tags", list[str])
    assert_type(p_tags, pgt.ParamRef[list[str]])

    assign = Guest.first_name.to("Kofi")
    assert_type(assign, pgt.Assign[Guest])
    _assign_compat: pgt.Assign = assign
    _ = _assign_compat

    # SetOps and CTEs
    q_union = pgd.union(q_all, q_all)
    assert_type(q_union, pgt.SetOp[Guest])

    c = pgd.cte("active_guests", q_all)
    q_with = pgd.with_(c, query=q_all)
    assert_type(q_with, pgt.WithQuery[Guest])

    # Prepared queries preserve read/write distinction
    pq_read = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_read, pgt.ReadPreparedQuery[Guest])
    assert_type(pq_read.bind(1), pgt.ReadBoundQuery[Guest])

    pq_write = pgd.prepare(pgd.delete(Guest).where(Guest.guest_id == p_gid))
    assert_type(pq_write, pgt.PreparedQuery[Guest])
    assert_type(pq_write.bind(1), pgt.BoundQuery[Guest])

    # DML RETURNING overloads & PG 18 OLD/NEW
    g_row = Guest(first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    ins_row = pgd.insert(Guest).values(g_row).returning(Guest)
    assert_type(ins_row, pgt.Returning[Guest])

    ins_cols = pgd.insert(Guest).values(g_row).returning(Guest.guest_id, Guest.first_name)
    assert_type(ins_cols, pgt.Returning[tuple[int, str]])

    upd_diff = (
        pgd.update(Guest)
        .set(Guest.first_name.to("Kofi II"))
        .where(Guest.guest_id == 1)
        .returning(pgd.old(Guest.first_name), pgd.new(Guest.first_name))
    )
    assert_type(upd_diff, pgt.Returning[tuple[str, str]])

    # Create / Patch DTOs
    c_dto = pgd.Create(Guest, first_name="Kofi", last_name="Mensah", email="k@dorm.io")
    assert_type(c_dto, pgd.Create[Guest])

    p_dto = pgd.Patch(Guest).set(Guest.first_name, "Kofi III")
    assert_type(p_dto, pgd.Patch[Guest])

    assert_type(pgd.select(Room), pgt.Select[Room])
    assert_type(pgd.select(Payment), pgt.Select[Payment])

    @dataclass(frozen=True, slots=True)
    class _NestedPaymentCard:
        payment_id: int
        guest: GuestCard

    q_nested = pgd.select(Payment).join(Guest).into(_NestedPaymentCard)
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
        pgd.select(Booking)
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
    ins_into_tbl = pgd.insert(Guest).values(g_row).returning(Guest).into(GuestCard)
    assert_type(ins_into_tbl, pgt.Returning[GuestCard])
    ins_into_cols = (
        pgd.insert(Guest).values(g_row).returning(Guest.guest_id, Guest.first_name).into(GuestCard)
    )
    assert_type(ins_into_cols, pgt.Returning[GuestCard])
    upd_into = (
        pgd.update(Guest)
        .set(Guest.first_name.to("Kofi III"))
        .where(Guest.guest_id == 1)
        .returning(Guest)
        .into(GuestCard)
    )
    assert_type(upd_into, pgt.Returning[GuestCard])
    del_into = pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest).into(GuestCard)
    assert_type(del_into, pgt.Returning[GuestCard])
    mrg_into = (
        pgd.merge(Guest)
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
    q_five = pgd.select(Guest).columns(
        Guest.guest_id, Guest.first_name, Guest.last_name, Guest.email, Guest.peanut_points
    )
    assert_type(q_five, pgt.Select[tuple[int, str, str, str, int]])

    q_eight = pgd.select(Guest).columns(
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
    total_pts = pgd.fn.sum(Guest.peanut_points)
    assert_type(total_pts, pgd.Expr[int | Decimal | None])
    assert_type(Guest.peanut_points + total_pts, pgd.Expr[int | Decimal | None])
    assert_type(total_pts + 5, pgd.Expr[int | Decimal | None])

    dec_col: pgd.Expr[Decimal] = pgd.lit(Decimal("10.00"))
    dec_opt: pgd.Expr[Decimal | None] = pgd.fn.sum(dec_col)
    assert_type(dec_col > 0, pgd.Expr[bool])
    assert_type(Guest.peanut_points * dec_col, pgd.Expr[Decimal])
    assert_type(dec_col / (dec_opt / Decimal(3) - dec_col), pgd.Expr[Decimal | None])

    dt_col: pgd.Expr[datetime] = pgd.lit(datetime(2026, 1, 1))
    assert_type(dt_col + Guest.peanut_points * pgd.lit(timedelta(minutes=30)), pgd.Expr[datetime])
    assert_type(dt_col - dt_col, pgd.Expr[timedelta])
    d_col: pgd.Expr[date] = pgd.lit(date(2026, 1, 1))
    assert_type(d_col + 5, pgd.Expr[date])
    assert_type(d_col - d_col, pgd.Expr[int])
    td_col: pgd.Expr[timedelta] = pgd.lit(timedelta(hours=1))
    assert_type(td_col * 2, pgd.Expr[timedelta])
    assert_type(2 * td_col, pgd.Expr[timedelta])

    # Unary negation preserves numeric/interval & nullable types
    assert_type(-Guest.peanut_points, pgd.Expr[int])
    assert_type(-DoorEvent.weight_kg, pgd.Expr[float])
    assert_type(-DoorEvent.tariff_eur, pgd.Expr[Decimal])
    assert_type(-td_col, pgd.Expr[timedelta])
    opt_int: pgd.Expr[int | None] = pgd.fn.min(Guest.peanut_points)
    opt_float: pgd.Expr[float | None] = pgd.fn.min(DoorEvent.weight_kg)
    opt_td: pgd.Expr[timedelta | None] = pgd.fn.nullif(td_col, timedelta(0))
    assert_type(-opt_int, pgd.Expr[int | None])
    assert_type(-opt_float, pgd.Expr[float | None])
    assert_type(-dec_opt, pgd.Expr[Decimal | None])
    assert_type(-opt_td, pgd.Expr[timedelta | None])

    # Floor division (// and reversed //) preserves int / Decimal / float & nullable types
    assert_type(Guest.peanut_points // 2, pgd.Expr[int])
    assert_type(7 // Guest.peanut_points, pgd.Expr[int])
    assert_type(opt_int // 2, pgd.Expr[int | None])
    assert_type(Guest.peanut_points // opt_int, pgd.Expr[int | None])
    assert_type(7 // opt_int, pgd.Expr[int | None])
    assert_type(dec_col // 2, pgd.Expr[Decimal])
    assert_type(dec_col // dec_col, pgd.Expr[Decimal])
    assert_type(dec_opt // 2, pgd.Expr[Decimal | None])
    assert_type(Guest.peanut_points // dec_col, pgd.Expr[Decimal])
    assert_type(Decimal(10) // Guest.peanut_points, pgd.Expr[Decimal])
    assert_type(DoorEvent.weight_kg // 2, pgd.Expr[float])
    assert_type(opt_float // 2, pgd.Expr[float | None])
    assert_type(Guest.peanut_points // 2.0, pgd.Expr[float])
    assert_type(10.0 // Guest.peanut_points, pgd.Expr[float])
    assert_type(total_pts // 2, pgd.Expr[int | Decimal | None])
    assert_type(10 // total_pts, pgd.Expr[int | Decimal | None])

    # RANGE BETWEEN timedelta / Decimal / float window frames
    _f_td = pgd.fn.range_between(
        (timedelta(minutes=5), pgd.enums.FrameOffsetDir.PRECEDING),
        pgd.enums.FrameBoundKind.CURRENT_ROW,
    )
    assert_type(_f_td, pgt.WindowFrame)

    # INSERT ... SELECT & multi-column join_cte
    ins_sel = pgd.insert(Guest).from_select(
        pgd.select(Guest).columns(Guest.first_name, Guest.last_name, Guest.email),
        columns=[Guest.first_name, Guest.last_name, Guest.email],
    )
    assert_type(ins_sel, pgt.InsertFromSelect[Guest])
    assert_type(ins_sel.returning(Guest), pgt.Returning[Guest])

    c_pair = pgd.cte("g_pair", pgd.select(Guest).columns(Guest.guest_id, Guest.email))
    q_cte_multi = pgd.select(Guest).join_cte(
        c_pair, on=[(Guest.guest_id, c_pair[Guest.guest_id]), (Guest.email, "email")]
    )
    assert_type(q_cte_multi, pgt.Select[Guest])

    # FTS, whole-row, json_object
    vec = pgd.fn.to_tsvector(Guest.first_name, config="english")
    q_ts = pgd.fn.websearch_to_tsquery("kofi", config="english")
    assert_type(vec.ts_match(q_ts), pgd.Expr[bool])
    assert_type(pgd.fn.ts_rank(vec, q_ts), pgd.Expr[float])
    assert_type(pgd.fn.row_to_json(Guest), pgd.Expr[pgt.JsonObject])
    assert_type(
        pgd.fn.json_object(id=Guest.guest_id, name=Guest.first_name), pgd.Expr[pgt.JsonObject]
    )

    # Multi-table DML, writable CTEs, lateral, combinators, funcs, and operators
    w_cte = pgd.cte("del_g", pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id))
    assert_type(w_cte, pgt.WriteCte)
    assert_type(pgd.with_(w_cte, query=pgd.select(Guest)), pgt.WriteWithQuery[Guest])
    assert_type(pgd.with_(c_pair, query=pgd.select(Guest)), pgt.WithQuery[Guest])
    assert_type(pgd.update(Guest).set(first_name="x").from_(c_pair), pgt.Update[Guest])
    assert_type(pgd.delete(Guest).using(c_pair), pgt.Delete[Guest])

    lat = pgd.lateral(pgd.select(Guest).columns(Guest.guest_id), alias="lg")
    assert_type(lat, pgt.LateralSubquery)
    assert_type(lat[Guest.guest_id], pgd.model.NamedExpr[int])
    assert_type(pgd.select(Guest).join_lateral(lat), pgt.Select[Guest])
    assert_type(pgd.select(Guest).pipe(lambda q: q.limit(5)), pgt.Select[Guest])

    opt_pred: pgd.Expr[bool] | None = None
    assert_type(pgd.and_(Guest.guest_id == 1, opt_pred), pgd.Expr[bool])
    assert_type(pgd.and_(opt_pred, opt_pred), pgd.Expr[bool] | None)
    assert_type(pgd.or_(Guest.guest_id == 1, opt_pred), pgd.Expr[bool])
    assert_type(pgd.or_(opt_pred), pgd.Expr[bool] | None)
    assert_type(pgd.select(Guest).where(opt_pred), pgt.Select[Guest])
    assert_type(pgd.select(Guest).where(opt_pred, Guest.guest_id == 1), pgt.Select[Guest])
    opt_name: str | None = "Kalahari" if bool(opt_pred) else None
    assert_type(
        pgd.select(Guest)
        .apply_if(opt_name, lambda q, n: q.where(Guest.last_name == n))
        .when(True, lambda q: q.limit(10)),
        pgt.Select[Guest],
    )
    assert_type(
        pgd.select(Guest).order_by(Guest.last_name.desc(), Guest.guest_id.asc()).seek_after("A", 1),
        pgt.Select[Guest],
    )
    assert_type(
        pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_before(10),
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
        pgd.select(Booking)
        .include(Payment, alias="payments", order_by=Payment.payment_id.asc(), limit=5)
        .include(Payment, alias="payment_dtos")
        .include(Guest, through=BookingGuest, alias="companions")
    )
    assert_type(q_inc, pgt.Select[Booking])
    assert_type(q_inc.into(_BookingIncluded), pgt.Select[_BookingIncluded])
    assert_type(pgd.fn.count(filter=Guest.peanut_points > 0), pgd.Expr[int])
    assert_type(
        pgd.fn.sum(Guest.peanut_points, filter=Guest.peanut_points > 0),
        pgd.Expr[int | Decimal | None],
    )
    assert_type(
        pgd.fn.avg(Guest.peanut_points, filter=Guest.peanut_points > 0), pgd.Expr[Decimal | None]
    )
    assert_type(
        pgd.fn.min(Guest.peanut_points, filter=Guest.peanut_points > 0), pgd.Expr[int | None]
    )
    assert_type(
        pgd.fn.max(Guest.peanut_points, filter=Guest.peanut_points > 0), pgd.Expr[int | None]
    )
    pipe_h: pgt.PipeHandle[Guest] = pgt.PipeHandle()
    assert_type(pipe_h.one_or_none(), Guest | None)

    assert_type(pgd.fn.coalesce(Guest.first_name, "anon"), pgd.Expr[str])
    assert_type(pgd.fn.nullif(Guest.first_name, ""), pgd.Expr[str | None])
    assert_type(pgd.fn.greatest(Guest.peanut_points, 0), pgd.Expr[int])
    assert_type(pgd.fn.least(Guest.peanut_points, 100), pgd.Expr[int])
    assert_type(pgd.fn.string_agg(Guest.first_name, ","), pgd.Expr[str | None])
    assert_type(pgd.fn.array_agg(Guest.guest_id), pgd.Expr[list[int] | None])
    assert_type(pgd.fn.bool_and(Guest.peanut_points > 0), pgd.Expr[bool | None])
    assert_type(pgd.fn.bool_or(Guest.peanut_points > 0), pgd.Expr[bool | None])
    assert_type(pgd.fn.percentile_cont(0.5, order_by=Guest.peanut_points), pgd.Expr[float | None])
    assert_type(Guest.first_name.not_ilike("%a%"), pgd.Expr[bool])
    assert_type(Guest.first_name.regex("^a"), pgd.Expr[bool])
    assert_type(pgd.constraint_name(Guest, Guest.email), str)
    assert_type(pgd.index_name(Guest, Guest.last_name, Guest.guest_id), str)
    reg_a = pgd.Registry(Guest)
    reg_b = pgd.Registry(Booking)
    assert_type(reg_a | reg_b, pgd.Registry)
    assert_type(reg_a + Booking, pgd.Registry)
    assert_type(reg_a.replace(Guest), pgd.Registry)
    assert_type(reg_a.to_svg_erd(focus=(Guest,)), str)
    assert_type(pgd.to_svg_erd(reg_a, Booking, focus=(Guest,)), str)
    cfg = pgd.PoolConfig(acquire_timeout=15.0, prepare_threshold=2, application_name="dorm")
    assert_type(cfg, pgd.PoolConfig)

    # Typed settings, unified subquery, row/DTO insert/update, casts, fold, ordering, STI Assign
    tenant_setting = pgd.setting("app.tenant_id", int)
    assert_type(tenant_setting.current(), pgd.Expr[int | None])
    assert_type(tenant_setting.current(missing_ok=False), pgd.Expr[int | None])
    assert_type(tenant_setting.current(missing_ok=False, empty_as_null=False), pgd.Expr[int])
    assert_type(tenant_setting.encode(42), str)

    sub_q = pgd.select(Guest).columns(Guest.peanut_points).limit(1)
    assert_type(pgd.subquery(sub_q), pgd.Expr[int | None])

    assert_type(pgd.insert(g_row), pgt.Insert[Guest])
    assert_type(
        pgd.insert(pgd.Create(Guest, first_name="Kofi", last_name="Dumbo", email="kofi@dorm.test")),
        pgt.Insert[Guest],
    )
    assert_type(
        pgd.update(pgd.Patch(Guest, first_name="Amina")).where(Guest.guest_id == 1),
        pgt.Update[Guest],
    )
    assert_type(Guest.peanut_points.cast(Decimal), pgd.Expr[Decimal])
    assert_type(pgd.cast(42, str), pgd.Expr[str])

    def _add_min_points(q: pgt.Select[Guest], v: int) -> pgt.Select[Guest]:
        return q.where(Guest.peanut_points >= v)

    assert_type(pgd.select(Guest).fold((1, 2), _add_min_points), pgt.Select[Guest])
    assert_type(
        pgd.select(Guest)
        .group_by(Guest.loyalty_tier_type_id)
        .having(None, pgd.fn.count() > 0)
        .columns(Guest.loyalty_tier_type_id),
        pgt.Select[tuple[LoyaltyTierType]],
    )
    assert_type(
        pgd.fn.row_number().over(
            partition_by=Guest.loyalty_tier_type_id, order_by=Guest.peanut_points
        ),
        pgd.Expr[int],
    )
    assert_type(
        pgd.fn.array_agg(Guest.guest_id, order_by=Guest.guest_id),
        pgd.Expr[list[int] | None],
    )
    assert_type(
        pgd.fn.string_agg(Guest.first_name, ",", order_by=Guest.first_name),
        pgd.Expr[str | None],
    )
    assert_type(
        pgd.insert(Guest)
        .values(g_row)
        .on_conflict_do_update(Guest.email, assignments=Guest.first_name.to("Kofi")),
        pgt.Insert[Guest],
    )
    assert_type(
        pgd.update(CleaningTask)
        .set(Task.summary.to("Mop hallway"), CleaningTask.extra_towels.to(4))
        .where(Task.task_id == 1),
        pgt.Update[CleaningTask],
    )
    assert_type(Room.amenities.array_append("spa"), pgd.Expr[list[str]])
    assert_type(Room.amenities.array_prepend("featured"), pgd.Expr[list[str]])
    assert_type(Room.amenities.array_cat(["wifi", "ramp"]), pgd.Expr[list[str]])
    assert_type(Room.amenities.array_remove("old"), pgd.Expr[list[str]])
    assert_type(Room.amenities.array_replace("old", "new"), pgd.Expr[list[str]])
    opt_names = pgd.fn.array_agg(Guest.first_name)
    assert_type(opt_names.array_append("Kofi"), pgd.Expr[list[str]])
    assert_type(opt_names.array_prepend("Kofi"), pgd.Expr[list[str]])
    assert_type(opt_names.array_cat(["Kofi"]), pgd.Expr[list[str]])
    assert_type(opt_names.array_cat(opt_names), pgd.Expr[list[str] | None])
    assert_type(Room.amenities.array_cat(opt_names), pgd.Expr[list[str]])
    assert_type(opt_names.array_remove("Kofi"), pgd.Expr[list[str] | None])
    assert_type(opt_names.array_replace("Kofi", "Amina"), pgd.Expr[list[str] | None])
    assert_type(pgd.fn.concat_template(t"{Guest.first_name} {Guest.last_name}"), pgd.Expr[str])
    assert_type(Guest.email.like_template(t"{'kofi'}%"), pgd.Expr[bool])
    assert_type(Guest.email.ilike_template(t"%{'dorm'}%"), pgd.Expr[bool])
    assert_type(Guest.phone.like_template(t"{'351'}%"), pgd.Expr[bool])


def test_typing_reveal_matrix_compiles_cleanly() -> None:
    q = pgd.select(Guest).into(GuestCard)
    assert "guest_id" in pgd.compile(q).sql
