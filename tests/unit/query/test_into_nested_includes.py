from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.query._internal import hydration_target
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingGuest,
    BookingStatusType,
    Charge,
    DoorEvent,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    SpeciesType,
)

_Q, _T = pgd.errors.QueryBuildError, TypeError
_CTE = pgd.cte("g_cte", pgd.select(Guest).columns(Guest.guest_id))
_SB = pgd.select(Booking)
_ON_BG = Booking.booking_id == BookingGuest.booking_id


@pytest.mark.parametrize(
    ("exc", "match", "base", "tbl", "kw"),
    [
        (_Q, "requires a Table-rooted Select", pgd.select(_CTE), Payment, {}),
        (_T, r"expects a pg\.Table or pg\.TypeTable", _SB, _CTE, {}),
        (_Q, "requires a non-empty alias", _SB, Payment, {"alias": "   "}),
        (_Q, "requires a non-negative integer", _SB, Payment, {"limit": -1}),
        (
            _Q,
            "cannot combine through= with on=",
            _SB,
            Guest,
            {"through": BookingGuest, "on": _ON_BG},
        ),
        (_Q, "Duplicate Select\\.include", _SB.include(pgd.include(Payment)), Payment, {}),
        (_Q, "requires Table\\.alias", pgd.select(Region), Region, {}),
        (_T, r"through=\.\.\.\) expects a pg\.Table", _SB, Guest, {"through": _CTE}),
        (
            _Q,
            "already part of the outer query",
            _SB.join(BookingGuest),
            Guest,
            {"through": BookingGuest},
        ),
    ],
)
def test_select_include_validation_errors(
    exc: type[Exception], match: str, base: Any, tbl: Any, kw: dict[str, Any]
) -> None:
    with pytest.raises(exc, match=match):
        base.include(pgd.include(tbl, **kw))


def test_select_include_sql_validation_and_into_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    from pgdorm.model import ResolvedForeignKey
    from pgdorm.query._internal import extract_coverage_cols

    # 1b. limit= requires order_by=, and compile requires .into(...)
    with pytest.raises(_Q, match=r"requires explicit order_by="):
        _SB.include(pgd.include(Payment, limit=2))
    with pytest.raises(_Q, match=r"requires \.into\(RowModel\)"):
        pgd.compile(_SB.include(pgd.include(Payment)))

    class _BookingPaymentsRow(BaseModel):
        booking_id: int
        payments: list[Payment]

    class _BookingCompanionsRow(BaseModel):
        booking_id: int
        companions: list[Guest]
        dorm_rooms: list[Room]
        species: list[SpeciesType]

    class _GuestRoomsRow(BaseModel):
        guest_id: int
        room: list[Room]

    # 2. 1:N direct include lowers via materialized CTE + = ANY(ARRAY(...)) + columnar array_agg
    q_1n = (
        pgd.select(Booking)
        .include(
            pgd.include(
                Payment,
                alias="payments",
                where=Payment.amount > Decimal(0),
                order_by=Payment.payment_id.asc(),
            )
        )
        .into(_BookingPaymentsRow)
    )
    sql_1n = pgd.compile(q_1n).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_1n
    assert "FROM desk.payment AS payment" in sql_1n
    assert "array_agg(payment.amount ORDER BY payment.payment_id ASC)" in sql_1n
    assert "payment.booking_id = ANY (ARRAY (" in sql_1n
    assert "GROUP BY payment.booking_id" in sql_1n
    assert ") AS _inc_payments ON _inc_payments._k0 = _pgd_inc_base._c0" in sql_1n
    assert "CROSS JOIN LATERAL" not in sql_1n

    # 3. 1:N include with limit lowers via _lim CTE + sequence order_by + scalar subquery in where
    sub_cte = pgd.cte("high_pay", pgd.select(Payment).columns(Payment.payment_id))
    q_lim = (
        pgd.select(Booking)
        .include(
            pgd.include(
                Payment,
                alias="payments",
                where=pgd.in_subquery(
                    Payment.payment_id, pgd.select(sub_cte).columns(sub_cte[Payment.payment_id])
                ),
                order_by=[Payment.payment_id, Payment.amount.desc()],
                limit=2,
            )
        )
        .into(_BookingPaymentsRow)
    )
    sql_lim = pgd.compile(q_lim).sql
    assert "WITH _lim AS (" in sql_lim
    assert "LIMIT $" in sql_lim
    assert "array_agg(_lim._c0) AS _a0" in sql_lim

    # 4. M:N through= include + aliased root + fallback to joined table + explicit on=
    b_alias = Booking.alias("b")
    q_mn = (
        pgd.select(b_alias)
        .join(Dormitory)
        .include(
            pgd.include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name)
        )
        .include(pgd.include(Room, alias="dorm_rooms"))
        .include(
            pgd.include(
                SpeciesType,
                alias="species",
                on=SpeciesType.pk == SpeciesType.SAVANNA,
            )
        )
        .into(_BookingCompanionsRow)
    )
    sql_mn = pgd.compile(q_mn).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_mn
    assert "FROM desk.booking_guest AS booking_guest" in sql_mn
    assert "JOIN desk.guest USING (guest_id)" in sql_mn
    assert "booking_guest.booking_id = ANY (ARRAY (" in sql_mn
    assert "room.dormitory_id = ANY (ARRAY (" in sql_mn
    assert "CROSS JOIN LATERAL (" in sql_mn  # non-equi on= stays LATERAL
    nn = dict(extract_coverage_cols(q_mn)[0])
    assert "booking_guest" in nn
    assert "guest" in nn

    # 5. JoinLintError on unindexed child FK unless allow_seq_scan(reason=...)
    unindexed_fk = ResolvedForeignKey(
        name="fk_room_unindexed",
        columns=("number",),
        ref_schema=Guest.__pg_schema__,
        ref_table=Guest.__pg_table__,
        ref_columns=("guest_id",),
        auto_index=False,
    )
    monkeypatch.setattr(Room, "__pg_resolved_fks__", (unindexed_fk,))
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        pgd.compile(pgd.select(Guest).include(pgd.include(Room)).into(_GuestRoomsRow))
    assert (
        "WITH _pgd_inc_base AS MATERIALIZED"
        in pgd.compile(
            pgd.select(Guest)
            .include(pgd.include(Room))
            .into(_GuestRoomsRow)
            .allow_seq_scan(reason="audit")
        ).sql
    )

    # 6. .into(...) collection binding, narrowing, subclass/ambiguous/missing/conflict errors
    class _PayDto(BaseModel):
        payment_id: int
        amount: Decimal

    class _BookingWithDtoList(BaseModel):
        booking_id: int
        payments: list[_PayDto]

    q_dto = pgd.select(Booking).include(pgd.include(Payment)).into(_BookingWithDtoList)
    sql_dto = pgd.compile(q_dto).sql
    assert "array_agg(payment.payment_id) AS _a0, array_agg(payment.amount) AS _a1" in sql_dto
    assert "_inc_payment._a0, _inc_payment._a1" in sql_dto

    class _BookingWithSubTable(BaseModel):
        booking_id: int
        transfers: list[Payment]

    q_sub = pgd.select(Booking).include(pgd.include(BankTransfer)).into(_BookingWithSubTable)
    sql_sub = pgd.compile(q_sub).sql
    assert "_inc_payment._a0" in sql_sub
    assert "payment.payment_method_type_id = $1" in sql_sub

    class _BookingWithTuple(BaseModel):
        booking_id: int
        payments: tuple[Payment, ...]

    assert (
        "_inc_payment._a0"
        in pgd.compile(
            pgd.select(Booking).include(pgd.include(Payment)).into(_BookingWithTuple)
        ).sql
    )
    assert (
        "_inc_payments._a0"
        in pgd.compile(
            pgd.select(Booking)
            .include(pgd.include(Payment, alias="payments"))
            .into(_BookingWithTuple)
        ).sql
    )

    # Scalar array column on DoorEvent (`tags: list[str]`) is NOT treated as nested include
    class _DoorFlat(BaseModel):
        door_event_id: int
        tags: list[str]

    assert "door_event_id, tags" in pgd.compile(pgd.select(DoorEvent).into(_DoorFlat)).sql

    # Missing include errors
    with pytest.raises(pgd.errors.QueryBuildError, match=r"does not match any \.include"):
        pgd.select(Booking).into(_BookingWithTuple)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"does not match any \.include"):
        pgd.select(Booking).into(_BookingWithDtoList)

    # Wrong table class matched by name
    class _WrongType(BaseModel):
        booking_id: int
        payments: list[Guest]

    with pytest.raises(pgd.errors.QueryBuildError, match="which is not a Guest"):
        pgd.select(Booking).include(pgd.include(Payment, alias="payments")).into(_WrongType)

    # Ambiguous includes
    class _AmbigTbl(BaseModel):
        booking_id: int
        items: list[Payment]

    with pytest.raises(pgd.errors.QueryBuildError, match="ambiguously matches multiple includes"):
        (
            pgd.select(Booking)
            .include(pgd.include(Payment, alias="p1"))
            .include(pgd.include(Payment, alias="p2"))
            .into(_AmbigTbl)
        )

    # Bad DTO field on included child
    class _BadPayDto(BaseModel):
        payment_id: int
        missing_col: str

    class _BookingBadDto(BaseModel):
        booking_id: int
        payments: list[_BadPayDto]

    with pytest.raises(pgd.errors.QueryBuildError, match="do not exist on Payment"):
        pgd.select(Booking).include(pgd.include(Payment, alias="payments")).into(_BookingBadDto)

    # Conflicting projections on same include
    class _OtherPayDto(BaseModel):
        payment_id: int

    class _ConflictProj(BaseModel):
        booking_id: int
        a: list[_PayDto]
        b: list[_OtherPayDto]

    with pytest.raises(pgd.errors.QueryBuildError, match="conflicting projections"):
        pgd.select(Booking).include(pgd.include(Payment)).into(_ConflictProj)

    # Array and custom extension columns use ROW(...) and TEXT casts inside array_agg
    monkeypatch.setattr(Payment.amount, "pg_type", "numeric(10,2)[]")
    row_sql = pgd.compile(
        pgd.select(Booking).include(pgd.include(Payment)).into(_BookingPaymentsRow)
    ).sql
    assert "array_agg(ROW(payment.amount))" in row_sql

    monkeypatch.setattr(Payment.amount, "pg_type", "custom:vector(8)")
    vec_sql = pgd.compile(
        pgd.select(Booking).include(pgd.include(Payment)).into(_BookingPaymentsRow)
    ).sql
    assert "array_agg(cast(payment.amount AS TEXT))" in vec_sql

    monkeypatch.setattr(Payment.amount, "pg_type", "custom:vector(8)[]")
    vec_arr_sql = pgd.compile(
        pgd.select(Booking).include(pgd.include(Payment)).into(_BookingPaymentsRow)
    ).sql
    assert "array_agg(ROW(cast(payment.amount AS TEXT[])))" in vec_arr_sql


def test_columns_include_and_into_composition_and_parity() -> None:
    @dataclass(frozen=True, slots=True)
    class _ChargeBrief:
        charge_id: int
        amount: Decimal

    @dataclass(frozen=True, slots=True)
    class _BookingProjectedDto:
        booking_id: int
        booking_status_type_id: BookingStatusType
        charges: list[_ChargeBrief]

    # Order 1: .columns(...) before .include(...).into(...)
    q_cols_first = (
        pgd.select(Booking)
        .columns(Booking.booking_id, Booking.booking_status_type_id)
        .include(pgd.include(Charge, alias="charges"))
        .into(_BookingProjectedDto)
    )
    sql_cols_first = pgd.compile(q_cols_first).sql
    assert "_pgd_inc_base._c0, _pgd_inc_base._c1, _inc_charges._a0, _inc_charges._a1" in (
        sql_cols_first
    )
    assert "array_agg(charge.charge_id) AS _a0, array_agg(charge.amount) AS _a1" in sql_cols_first
    assert "charge.description" not in sql_cols_first

    from pgdorm.query._internal import NestedIntoTarget

    inc_t = hydration_target(q_cols_first)
    assert isinstance(inc_t, NestedIntoTarget)
    # Scalar leaf for booking_status_type_id carries BookingStatusType + non-null post-process
    sc_map = {s.field_name: s for s in inc_t.plan.scalars}
    assert sc_map["booking_status_type_id"].col_index == 1
    assert sc_map["booking_status_type_id"].post == (
        BookingStatusType,
        None,
        True,
        False,
        None,
        "_BookingProjectedDto.booking_status_type_id",
    )

    # Order 2: .include(...) before .columns(...).into(...)
    q_inc_first = (
        pgd.select(Booking)
        .include(pgd.include(Charge, alias="charges"))
        .columns(Booking.booking_id, Booking.booking_status_type_id)
        .into(_BookingProjectedDto)
    )
    assert pgd.compile(q_inc_first).sql == sql_cols_first

    # SelectedExprs + aliased Table + joined Table + scalar subquery (search_path rebuild)
    d_alias = Dormitory.alias("d")
    sub_cnt = pgd.subquery(
        pgd.select(Room).columns(pgd.fn.count()).where(Room.dormitory_id == d_alias.dormitory_id)
    )

    @dataclass(frozen=True, slots=True)
    class _DormExprDto:
        dormitory_id: int
        dorm_title: str
        region_name: str
        room_total: int
        rooms: tuple[Room, ...]

    r_alias = Region.alias("reg")
    q_exprs = (
        pgd.select(d_alias)
        .join(r_alias)
        .columns(
            d_alias.dormitory_id,
            d_alias.name.alias("dorm_title"),
            r_alias.name.alias("region_name"),
            sub_cnt.alias("room_total"),
        )
        .include(pgd.include(Room, alias="rooms"))
        .into(_DormExprDto)
    )
    sql_exprs = pgd.compile(q_exprs, search_path="core").sql
    assert "array_agg(ROW(room.amenities))" in sql_exprs
    assert "_inc_rooms._a0" in sql_exprs
    assert "AS dorm_title" in sql_exprs
    assert "AS region_name" in sql_exprs

    # SelectedExprs without subqueries + unaliased join + CTE join
    reg_cte = pgd.cte("reg_cte", pgd.select(Region).columns(Region.region_id))

    @dataclass(frozen=True, slots=True)
    class _DormSimpleExprDto:
        dormitory_id: int
        dorm_title: str
        rooms: list[Room]

    q_simple_expr = (
        pgd.select(Dormitory)
        .join(Region)
        .join_cte(reg_cte, Dormitory.region_id, reg_cte[Region.region_id])
        .columns(Dormitory.dormitory_id, Dormitory.name.alias("dorm_title"))
        .include(pgd.include(Room, alias="rooms"))
        .into(_DormSimpleExprDto)
    )
    sql_simple = pgd.compile(q_simple_expr).sql
    assert "array_agg(ROW(room.amenities))" in sql_simple
    assert "_inc_rooms._a0" in sql_simple
    assert "WITH reg_cte AS (" in sql_simple
    assert ",\n_pgd_inc_base AS MATERIALIZED (" in sql_simple

    @dataclass(frozen=True, slots=True)
    class _ExtraDto:
        booking_id: int
        booking_status_type_id: BookingStatusType
        ghost_field: str
        charges: list[_ChargeBrief]

    @dataclass(frozen=True, slots=True)
    class _MissingProjDto:
        booking_id: int
        charges: list[_ChargeBrief]

    @dataclass(frozen=True, slots=True)
    class _MissingIncDto:
        booking_id: int
        booking_status_type_id: BookingStatusType

    # Exact 1-to-1 parity error guardrails
    d_inc = pgd.select(Dormitory)
    b_inc = pgd.select(Booking).columns(Booking.booking_id, Booking.booking_status_type_id)
    for match, q, dto in (
        (
            r"requires \.alias\(\.\.\.\)",
            d_inc.columns(Dormitory.dormitory_id, pgd.func("upper", Dormitory.name)),
            _DormSimpleExprDto,
        ),
        (
            "Duplicate projected column name",
            d_inc.join(Region).columns(Dormitory.name, Region.name),
            _DormSimpleExprDto,
        ),
        ("ghost_field", b_inc, _ExtraDto),
        (r"Projected column\(s\) \['booking_status_type_id'\]", b_inc, _MissingProjDto),
        (r"Select\.include\(\.\.\.\) alias\(es\) \['charges'\]", b_inc, _MissingIncDto),
        (
            "collides between",
            pgd.select(Booking).columns(
                Booking.booking_id, Booking.reference_code.alias("charges")
            ),
            _MissingProjDto,
        ),
    ):
        inc_tbl = Room if dto is _DormSimpleExprDto else Charge
        inc_alias = "rooms" if dto is _DormSimpleExprDto else "charges"
        with pytest.raises(_Q, match=match):
            q.include(pgd.include(inc_tbl, alias=inc_alias)).into(dto)


def test_decorrelated_include_order_limit_distinct_cte_and_fallbacks() -> None:
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _PayLite:
        payment_id: int
        amount: Decimal

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingRefPayments:
        reference_code: str
        payments: list[_PayLite]

    # 1. Unprojected FK key + unprojected ORDER BY + LIMIT/OFFSET + expression ORDER BY
    q_paged = (
        pgd.select(Booking)
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .order_by(Booking.created_at.desc(), pgd.func("lower", Booking.reference_code).asc())
        .limit(5)
        .offset(2, reason="unit pagination check")
        .into(_BookingRefPayments)
    )
    sql_paged = pgd.compile(q_paged).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_paged
    assert "LIMIT $" in sql_paged
    assert "OFFSET $" in sql_paged
    assert "ORDER BY _pgd_inc_base._ob" in sql_paged

    # 2. Mixed decorrelated include + limit= LATERAL include in the same query
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingMixed:
        booking_id: int
        payments: list[_PayLite]
        top_charges: list[Charge]

    q_mixed = (
        pgd.select(Booking)
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .include(
            pgd.include(Charge, alias="top_charges", order_by=Charge.charge_id.desc(), limit=2)
        )
        .into(_BookingMixed)
    )
    sql_mixed = pgd.compile(q_mixed).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_mixed
    assert "payment.booking_id = ANY (ARRAY (" in sql_mixed
    assert "CROSS JOIN LATERAL (" in sql_mixed
    assert "charge.booking_id = _pgd_inc_base._c0" in sql_mixed

    # 3. SELECT DISTINCT with unprojected correlation key falls back cleanly to LATERAL columnar
    q_dist = (
        pgd.select(Booking)
        .distinct()
        .include(pgd.include(Payment, alias="payments"))
        .into(_BookingRefPayments)
    )
    sql_dist = pgd.compile(q_dist).sql
    assert "CROSS JOIN LATERAL (" in sql_dist
    assert "array_agg(payment.payment_id) AS _a0" in sql_dist

    # 4. Custom on= referencing outer table alongside decorrelatable include falls back cleanly
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingCustomOn:
        booking_id: int
        payments: list[_PayLite]
        charges: list[Charge]

    q_custom = (
        pgd.select(Booking)
        .include(pgd.include(Payment, alias="payments"))
        .include(pgd.include(Charge, alias="charges", on=Charge.booking_id == Booking.booking_id))
        .into(_BookingCustomOn)
    )
    sql_custom = pgd.compile(q_custom).sql
    assert "CROSS JOIN LATERAL (" in sql_custom

    # 5. Child table with array column (Room.amenities: text[]) keeps CTE decorrelation via ROW()
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormFullRooms:
        code: str
        rooms: list[Room]

    q_arr = pgd.select(Dormitory).include(pgd.include(Room, alias="rooms")).into(_DormFullRooms)
    sql_arr = pgd.compile(q_arr).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_arr
    assert "room.dormitory_id = ANY (ARRAY (" in sql_arr
    assert "array_agg(ROW(room.amenities))" in sql_arr
    assert "_inc_rooms._a0" in sql_arr

    # 6. Explicit pgd.with_(user_cte, query=select.include(...)) flattens into one valid WITH
    user_cte = pgd.cte("confirmed_bk", pgd.select(Booking).columns(Booking.booking_id))
    q_with = pgd.with_(
        user_cte,
        query=(
            pgd.select(Booking)
            .join_cte(user_cte, Booking.booking_id, user_cte[Booking.booking_id])
            .include(pgd.include(Payment, alias="payments"))
            .into(_BookingRefPayments)
        ),
    )
    sql_with = pgd.compile(q_with).sql
    assert sql_with.startswith("WITH confirmed_bk AS (")
    assert ",\n_pgd_inc_base AS MATERIALIZED (" in sql_with
    assert sql_with.count("WITH ") == 1

    # 7. Base CTE name collision avoids clashing with an outer alias named `_pgd_inc_base`
    base_clash = Booking.alias("_pgd_inc_base")
    q_clash = (
        pgd.select(base_clash)
        .include(pgd.include(Payment, alias="payments"))
        .into(_BookingRefPayments)
    )
    assert "WITH _pgd_inc_base_1 AS MATERIALIZED (" in pgd.compile(q_clash).sql

    # 8. SELECT DISTINCT + expression/unprojected ORDER BY falls back cleanly to LATERAL columnar
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingIdPayments:
        booking_id: int
        payments: list[_PayLite]

    q_dist_expr_ob = (
        pgd.select(Booking)
        .distinct()
        .include(pgd.include(Payment, alias="payments"))
        .order_by(pgd.func("lower", Booking.reference_code).asc())
        .into(_BookingIdPayments)
    )
    assert "CROSS JOIN LATERAL (" in pgd.compile(q_dist_expr_ob).sql

    q_dist_col_ob = (
        pgd.select(Booking)
        .distinct()
        .include(pgd.include(Payment, alias="payments"))
        .order_by(Booking.created_at.asc())
        .into(_BookingIdPayments)
    )
    assert "CROSS JOIN LATERAL (" in pgd.compile(q_dist_col_ob).sql

    # DISTINCT where parent join key IS projected (and no unprojected ORDER BY) avoids LATERAL
    q_dist_projected = (
        pgd.select(Booking)
        .distinct()
        .columns(Booking.booking_id)
        .include(pgd.include(Payment, alias="payments"))
        .into(_BookingIdPayments)
    )
    sql_dist_proj = pgd.compile(q_dist_projected).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_dist_proj
    assert "CROSS JOIN LATERAL (" not in sql_dist_proj

    # 9. Include alongside a join_lateral() compiles cleanly via decorrelated CTE
    lat_note = pgd.lateral(
        pgd.select(Charge)
        .columns(Charge.charge_id)
        .where(Charge.booking_id == Booking.booking_id)
        .order_by(Charge.charge_id.asc())
        .limit(1),
        alias="top_c",
    )
    q_with_lat = (
        pgd.select(Booking)
        .join_lateral(lat_note, kind=pgd.enums.LateralJoinKind.LEFT)
        .include(pgd.include(Payment, alias="payments"))
        .into(_BookingIdPayments)
    )
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in pgd.compile(q_with_lat).sql

    # 10. Composite FK correlation (`RatePlan` -> `StayQuote`) uses tuple IN (SELECT DISTINCT ...)
    from tests.test_support.dorm import RatePlan, StayQuote

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _StayQuoteBrief:
        stay_quote_id: int

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RatePlanQuotes:
        rate_plan_id: int
        quotes: list[_StayQuoteBrief]

    q_comp = (
        pgd.select(RatePlan)
        .include(pgd.include(StayQuote, alias="quotes", order_by=StayQuote.stay_quote_id.asc()))
        .into(_RatePlanQuotes)
    )
    sql_comp = pgd.compile(q_comp).sql
    assert "WITH _pgd_inc_base AS MATERIALIZED (" in sql_comp
    assert "IN (\n    SELECT DISTINCT _pgd_inc_base._k0, _pgd_inc_base._c0" in sql_comp
    assert (
        "ON _inc_quotes._k0 = _pgd_inc_base._k0 AND _inc_quotes._k1 = _pgd_inc_base._c0" in sql_comp
    )

    # 11. M:N `through=` with `limit=` keeps correlated LATERAL join
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingTopCompanions:
        booking_id: int
        companions: list[Guest]

    q_m2m_lim = (
        pgd.select(Booking)
        .include(
            pgd.include(
                Guest,
                through=BookingGuest,
                alias="companions",
                order_by=Guest.first_name.asc(),
                limit=2,
            )
        )
        .into(_BookingTopCompanions)
    )
    sql_m2m_lim = pgd.compile(q_m2m_lim).sql
    assert "CROSS JOIN LATERAL (" in sql_m2m_lim
    assert "JOIN desk.guest USING (guest_id)" in sql_m2m_lim
