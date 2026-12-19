from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, NamedTuple, assert_type
from uuid import UUID, uuid4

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
    assert_type(assign, pg.Assign[Guest])
    _assign_compat: pg.Assign = assign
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
    assert_type(pg.row_to_json(Guest), pg.Expr[pg.JsonObject])
    assert_type(pg.json_object(id=Guest.guest_id, name=Guest.first_name), pg.Expr[pg.JsonObject])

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
    assert_type(tenant_setting.current(missing_ok=False), pg.Expr[int])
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


def check_model_sugar_typing() -> None:
    class SugarOwner(pg.Table, schema="public"):
        sugar_owner_id: pg.Col[int] = pg.pk()
        handle: pg.Col[Annotated[str, pg.MaxLen(80)]] = pg.col(unique=True, index=True)
        parent_id: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        bio: pg.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.handle != ""),)

    class SugarLedger(pg.Table, schema="public"):
        sugar_ledger_id: pg.Col[int] = pg.pk()
        sugar_owner_id: pg.Col[int] = pg.fk(
            SugarOwner, on_delete=pg.enums.OnDelete.CASCADE, unique=True
        )
        amount: pg.Col[Annotated[Decimal, pg.Numeric(10, 2)]] = pg.col(default=Decimal("0.00"))

    owner = SugarOwner(handle="kofi", bio="keeper")
    owner_explicit = SugarOwner(sugar_owner_id=10, handle="kofi", bio="keeper")
    assert_type(owner.handle, str)
    assert_type(owner_explicit.sugar_owner_id, int)
    assert_type(owner.parent_id, int | None)
    assert_type(owner.bio, str)

    ledger = SugarLedger(sugar_owner_id=1)
    assert_type(ledger.sugar_owner_id, int)
    assert_type(ledger.amount, Decimal)

    class ExtAuthUser(pg.Table, schema="auth", read_only=True):
        id: pg.Col[int] = pg.pk()
        code: pg.Col[str]

    class ClientIdOrder(pg.Table, schema="public"):
        client_id_order_id: pg.Col[int] = pg.pk()
        order_uuid: pg.Col[UUID] = pg.public_id(server_managed=False, default=pg.UNSET)
        explicit_uuid: pg.Col[UUID] = pg.public_id(4, server_managed=False)
        server_uuid: pg.Col[UUID] = pg.public_id(4, server_managed=True)
        ext_auth_user_id: pg.Col[int] = pg.logical_fk(ExtAuthUser, immutable=True)
        reviewer_ext_auth_user_code: pg.Col[str | None] = pg.logical_fk(
            ExtAuthUser.code, default=None
        )
        tenant_code: pg.Col[str] = pg.col(immutable=True)

    o_default = ClientIdOrder(explicit_uuid=uuid4(), ext_auth_user_id=7, tenant_code="eu")
    o_explicit = ClientIdOrder(
        order_uuid=uuid4(),
        explicit_uuid=uuid4(),
        ext_auth_user_id=7,
        reviewer_ext_auth_user_code="rev",
        tenant_code="eu",
    )
    assert_type(o_default.order_uuid, UUID)
    assert_type(o_explicit.order_uuid, UUID)
    assert_type(o_default.explicit_uuid, UUID)
    assert_type(o_default.server_uuid, UUID)
    assert_type(o_default.ext_auth_user_id, int)
    assert_type(o_default.reviewer_ext_auth_user_code, str | None)
    assert_type(
        pg.Create(ClientIdOrder, ext_auth_user_id=7, tenant_code="eu"),
        pg.Create[ClientIdOrder],
    )
    assert_type(
        pg.Create(ClientIdOrder, order_uuid=uuid4(), ext_auth_user_id=7, tenant_code="eu"),
        pg.Create[ClientIdOrder],
    )

    gp = Room.alias("gp")
    upd_alias = (
        pg.update(Room).from_(gp).set(floor=gp.floor).where(Room.dormitory_id == gp.dormitory_id)
    )
    assert_type(upd_alias, pgt.Update[Room])
    del_alias = pg.delete(Room).using(gp).where(Room.dormitory_id == gp.dormitory_id)
    assert_type(del_alias, pgt.Delete[Room])
    sp_alias = LoyaltyTierType.alias("lt")
    upd_tt = (
        pg.update(Guest)
        .from_(sp_alias)
        .set(first_name="A")
        .where(Guest.loyalty_tier_type_id == sp_alias.pk)
    )
    assert_type(upd_tt, pgt.Update[Guest])
    del_tt = pg.delete(Guest).using(sp_alias).where(Guest.loyalty_tier_type_id == sp_alias.pk)
    assert_type(del_tt, pgt.Delete[Guest])


def check_runtime_shortcuts_and_read_pipeline_typing(
    pool: pg.Pool,
    read_pool: pgt.ReadPool,
    tx: pg.Transaction,
    read_tx: pgt.ReadTransaction,
) -> None:
    # New pgdorm.typing exports
    _t_aliased: type[pgt.AliasedExpr[int]] = pgt.AliasedExpr
    _t_bound: type[pgt.BoundCol[Guest, str]] = pgt.BoundCol
    _t_named: type[pgt.NamedExpr[int]] = pgt.NamedExpr
    _t_policy: type[pgt.PolicyCmd] = pgt.PolicyCmd
    _t_rpipe: type[pgt.ReadPipeline] = pgt.ReadPipeline
    _t_setting: type[pgt.Setting[int]] = pgt.Setting
    _ = (_t_aliased, _t_bound, _t_named, _t_policy, _t_rpipe, _t_setting)

    dorm_id_setting: pgt.Setting[int] = pg.setting("app.dormitory_id", int)
    role_setting: pgt.Setting[str] = pg.setting("app.role", str)

    async def _exercise() -> None:
        async with pool.transaction(
            local_settings={dorm_id_setting: 1, role_setting: "desk", "statement_timeout": "2s"}
        ) as wtx:
            assert_type(wtx, pg.Transaction)
        async with pool.read_transaction(local_settings={dorm_id_setting: 2}) as rtx1:
            assert_type(rtx1, pgt.ReadTransaction)
        async with read_pool.read_transaction(local_settings={dorm_id_setting: 3}) as rtx2:
            assert_type(rtx2, pgt.ReadTransaction)

        # ReadPool.explain accepts ReadQuery
        plan = await read_pool.explain(pg.select(Guest))
        assert_type(plan, pgt.ExplainPlan)

        # Overloaded get / exists / scalar / scalar_or_none on ReadPool & Pool
        assert_type(await read_pool.get(Guest, 1), Guest | None)
        assert_type(await read_pool.get(Guest.email, "a@b.org"), Guest | None)
        assert_type(await read_pool.exists(pg.select(Guest)), bool)
        assert_type(await read_pool.exists(Guest, 1), bool)
        assert_type(await read_pool.exists(Guest.email, "a@b.org"), bool)
        assert_type(await read_pool.scalar(pg.count()), int)
        assert_type(
            await read_pool.scalar_or_none(pg.select(Guest).columns(Guest.email)),
            str | None,
        )
        assert_type(
            await pool.scalar(
                pg.insert(Guest)
                .values(Guest(email="a@b.org", first_name="A", last_name="B"))
                .returning(Guest.guest_id)
            ),
            int,
        )

        # F1-full insert & single-row keyed update
        g_create = pg.Create(Guest, email="a@b.org", first_name="A", last_name="B")
        g_ins = await pool.insert(g_create, tag="g.ins")
        assert_type(g_ins, Guest)
        g_card = await pool.insert(g_create, into=GuestCard, tag="g.ins_card")
        assert_type(g_card, GuestCard)

        g_patch = pg.Patch(Guest, peanut_points=10)
        assert_type(await pool.update(g_patch, 1), Guest)
        assert_type(await pool.update(g_patch, 1, into=GuestCard), GuestCard)
        assert_type(await pool.update(g_patch, "a@b.org", by=Guest.email), Guest)
        assert_type(
            await pool.update(g_patch, "a@b.org", by=Guest.email, into=GuestCard, tag="g.upd"),
            GuestCard,
        )
        assert_type(await pool.update(g_ins, g_patch), Guest)
        assert_type(await pool.update(g_ins, g_patch, into=GuestCard, tag="g.upd_inst"), GuestCard)

        # ReadPipeline on ReadPool and ReadTransaction
        async with read_pool.pipeline() as rpipe:
            assert_type(rpipe, pgt.ReadPipeline)
            h_g = rpipe.get(Guest.email, "a@b.org")
            assert_type(h_g, pgt.PipeHandle[Guest])
            h_ex = rpipe.exists(Guest.email, "a@b.org")
            assert_type(h_ex, pgt.PipeHandle[bool])
            h_cnt = rpipe.scalar(pg.count())
            assert_type(h_cnt, pgt.PipeHandle[int])
            h_opt = rpipe.add(pg.select(Guest).columns(Guest.email))
            assert_type(h_opt, pgt.PipeHandle[tuple[str]])
            h_col = rpipe.add(pg.select(Guest).columns(Guest.guest_id))
            assert_type(h_col, pgt.PipeHandle[tuple[int]])
        assert_type(h_g.one_or_none(), Guest | None)
        assert_type(h_ex.scalar(), bool)
        assert_type(h_cnt.scalar(), int)
        assert_type(h_opt.scalar_or_none(), str | None)
        assert_type(h_col.scalar(), int)
        assert_type(h_col.scalar_or_none(), int | None)

        async with read_tx.pipeline() as rtpipe:
            assert_type(rtpipe, pgt.ReadPipeline)

        async with tx.pipeline() as wpipe:
            assert_type(wpipe, pgt.Pipeline)
            assert_type(wpipe.insert(g_create, into=GuestCard), pgt.PipeHandle[GuestCard])
            assert_type(
                wpipe.update(g_patch, "a@b.org", by=Guest.email, into=GuestCard),
                pgt.PipeHandle[GuestCard],
            )
            assert_type(wpipe.update(g_ins, g_patch), pgt.PipeHandle[Guest])

        # currval in Update.set, on_conflict_do_update, and Merge
        _upd_cv = (
            pg.update(Room)
            .set(dormitory_id=pg.currval(Dormitory.dormitory_id))
            .where(Room.room_id == 1)
        )
        assert_type(_upd_cv, pgt.Update[Room])
        _upd_cv_assign = (
            pg.update(Room)
            .set(Room.dormitory_id.to(pg.currval(Dormitory.dormitory_id)))
            .where(Room.room_id == 1)
        )
        assert_type(_upd_cv_assign, pgt.Update[Room])
        _mrg_cv = (
            pg.merge(Room)
            .using(Room)
            .on(Room.room_id)
            .when_matched_update(Room.dormitory_id.to(pg.currval(Dormitory.dormitory_id)))
        )
        assert_type(_mrg_cv, pgt.Merge[Room, Room])

        # Select.columns(...) + .include(...) + .into(Dto) and TypeTable tuple reveals
        @dataclass(frozen=True, slots=True)
        class _DormRoomsDto:
            dormitory_id: int
            name: str
            rooms: list[Room]

        _q_proj_inc = (
            pg.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.name)
            .include(Room, alias="rooms")
            .into(_DormRoomsDto)
        )
        assert_type(_q_proj_inc, pgt.Select[_DormRoomsDto])

        _q_tt_cols = pg.select(Booking).columns(Booking.booking_id, Booking.booking_status_type_id)
        assert_type(_q_tt_cols, pgt.Select[tuple[int, BookingStatusType]])
        _q_tt_ret = (
            pg.update(Booking)
            .set(reference_code="X")
            .where(Booking.booking_id == 1)
            .returning(
                pg.old(Booking.booking_status_type_id),
                pg.new(Booking.booking_status_type_id),
            )
        )
        assert_type(_q_tt_ret, pgt.Returning[tuple[BookingStatusType, BookingStatusType]])

        # Declarative RBAC & RLS model types
        _role = pg.Role("app_user").grant(
            pg.Grant.schema("dorm"),
            pg.Grant.table(Guest, privileges=(pg.enums.Privilege.SELECT,)),
            pg.Grant.tables("dorm"),
            pg.Grant.sequences("dorm"),
        )
        assert_type(_role, pgt.Role)
        assert_type(_role.grants, tuple[pgt.Grant, ...])
        _pol = pg.Policy(
            "guest_read",
            cmd=pg.enums.PolicyCmd.SELECT,
            roles=(_role, "PUBLIC"),
            using=Guest.marketing_opt_in,
        )
        assert_type(_pol, pgt.Policy)
        _rbac_reg = pg.Registry(Guest, roles=(_role,))
        assert_type(_rbac_reg.roles, tuple[pgt.Role, ...])
        assert_type(_rbac_reg.freeze().roles, tuple[pgt.Role, ...])
        assert_type(pg.enums.DefaultPrivilegeObject("TABLES"), pgt.DefaultPrivilegeObject)

        # Typed role= transactions and ScopedPool / ScopedReadPool views
        _t_scoped_rw: type[pgt.ScopedPool] = pg.ScopedPool
        _t_scoped_ro: type[pgt.ScopedReadPool] = pg.ScopedReadPool
        _ = (_t_scoped_rw, _t_scoped_ro)

        async with pool.transaction(role=_role, local_settings={dorm_id_setting: 1}) as role_tx:
            assert_type(role_tx, pg.Transaction)
        async with pool.transaction(role=_role, read_only=True) as role_rtx:
            assert_type(role_rtx, pgt.ReadTransaction)
        async with read_pool.read_transaction(role=_role) as ro_role_tx:
            assert_type(ro_role_tx, pgt.ReadTransaction)

        scoped_rw = pool.as_role(_role, local_settings={dorm_id_setting: 1})
        assert_type(scoped_rw, pg.ScopedPool)
        scoped_ro = read_pool.as_role(_role, local_settings={dorm_id_setting: 1})
        assert_type(scoped_ro, pg.ScopedReadPool)
        assert_type(scoped_rw.read_only(), pg.ScopedReadPool)
        assert_type(await scoped_ro.all(pg.select(Guest)), list[Guest])
        assert_type(await scoped_ro.json_one_or_none(pg.select(Guest)), bytes | None)
        assert_type(await scoped_rw.json_one_or_none(pg.select(Guest)), bytes | None)
        assert_type(await scoped_rw.insert(g_create), Guest)
        assert_type(await scoped_rw.execute(pg.delete(Guest).where(Guest.guest_id == 1)), int)
        async with scoped_ro.read_transaction() as s_rtx:
            assert_type(s_rtx, pgt.ReadTransaction)
        async with scoped_rw.transaction() as s_tx:
            assert_type(s_tx, pg.Transaction)
        async with scoped_rw.transaction(read_only=True) as s_tx_ro:
            assert_type(s_tx_ro, pgt.ReadTransaction)
        async with scoped_ro.pipeline() as s_rpipe:
            assert_type(s_rpipe, pgt.ReadPipeline)
        async with scoped_rw.pipeline() as s_wpipe:
            assert_type(s_wpipe, pgt.Pipeline)

    _ = _exercise


def test_typing_reveal_matrix_compiles_cleanly() -> None:
    q = pg.select(Guest).into(GuestCard)
    assert "guest_id" in pg.compile(q).sql
