from dataclasses import dataclass
from decimal import Decimal

import pytest
from pydantic import BaseModel

import pgdorm as pg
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


def test_select_include_sql_validation_and_into_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    from pgdorm.model import ResolvedForeignKey
    from pgdorm.query._internal import extract_not_null_cols

    # 1. Argument validation
    cte = pg.cte("g_cte", pg.select(Guest).columns(Guest.guest_id))
    with pytest.raises(pg.QueryBuildError, match="requires a Table-rooted Select"):
        pg.select(cte).include(Payment)
    with pytest.raises(TypeError, match=r"expects a pg\.Table or pg\.TypeTable"):
        pg.select(Booking).include(cte)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="requires a non-empty alias"):
        pg.select(Booking).include(Payment, alias="   ")
    with pytest.raises(pg.QueryBuildError, match="requires a non-negative integer"):
        pg.select(Booking).include(Payment, limit=-1)
    with pytest.raises(pg.QueryBuildError, match="cannot combine through= with on="):
        pg.select(Booking).include(
            Guest, through=BookingGuest, on=Booking.booking_id == BookingGuest.booking_id
        )
    with pytest.raises(pg.QueryBuildError, match="Duplicate Select\\.include"):
        pg.select(Booking).include(Payment).include(Payment)
    with pytest.raises(pg.QueryBuildError, match="requires Table\\.alias"):
        pg.select(Region).include(Region)
    with pytest.raises(TypeError, match=r"through=\.\.\.\) expects a pg\.Table"):
        pg.select(Booking).include(Guest, through=cte)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="already part of the outer query"):
        pg.select(Booking).join(BookingGuest).include(Guest, through=BookingGuest)

    # 1b. limit= requires order_by=, and compile requires .into(...)
    with pytest.raises(pg.QueryBuildError, match=r"requires explicit order_by="):
        pg.select(Booking).include(Payment, limit=2)
    with pytest.raises(pg.QueryBuildError, match=r"requires \.into\(RowModel\)"):
        pg.compile(pg.select(Booking).include(Payment))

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

    # 2. 1:N direct include + numeric::text cast + explicit alias forcing lateral qualification
    q_1n = (
        pg.select(Booking)
        .include(
            Payment,
            alias="payments",
            where=Payment.amount > Decimal(0),
            order_by=Payment.payment_id.asc(),
        )
        .into(_BookingPaymentsRow)
    )
    sql_1n = pg.compile(q_1n).sql
    assert "CROSS JOIN LATERAL (" in sql_1n
    assert "FROM desk.payment AS payment" in sql_1n
    assert "cast(payment.amount AS TEXT)" in sql_1n
    assert "jsonb_agg(jsonb_build_array(" in sql_1n
    assert "ORDER BY payment.payment_id ASC" in sql_1n
    assert "payment.booking_id = booking.booking_id" in sql_1n
    assert ") AS _inc_payments" in sql_1n
    assert ") AS _inc_payments ON TRUE" not in sql_1n

    # 3. 1:N include with limit lowers via _lim CTE + sequence order_by + scalar subquery in where
    sub_cte = pg.cte("high_pay", pg.select(Payment).columns(Payment.payment_id))
    q_lim = (
        pg.select(Booking)
        .include(
            Payment,
            alias="payments",
            where=pg.in_subquery(
                Payment.payment_id, pg.select(sub_cte).columns(sub_cte[Payment.payment_id])
            ),
            order_by=[Payment.payment_id, Payment.amount.desc()],
            limit=2,
        )
        .into(_BookingPaymentsRow)
    )
    sql_lim = pg.compile(q_lim).sql
    assert "WITH _lim AS (" in sql_lim
    assert "LIMIT $" in sql_lim
    assert "jsonb_agg(_lim._row)" in sql_lim

    # 4. M:N through= include + aliased root + fallback to joined table + explicit on=
    b_alias = Booking.alias("b")
    q_mn = (
        pg.select(b_alias)
        .join(Dormitory)
        .include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name)
        .include(Room, alias="dorm_rooms")
        .include(
            SpeciesType,
            alias="species",
            on=SpeciesType.pk == SpeciesType.SAVANNA,
        )
        .into(_BookingCompanionsRow)
    )
    sql_mn = pg.compile(q_mn).sql
    assert "FROM desk.booking_guest AS booking_guest" in sql_mn
    assert "JOIN desk.guest USING (guest_id)" in sql_mn
    assert "booking_guest.booking_id = b.booking_id" in sql_mn
    assert "room.dormitory_id = dormitory.dormitory_id" in sql_mn
    nn = dict(extract_not_null_cols(q_mn))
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
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(Guest).include(Room).into(_GuestRoomsRow))
    assert (
        "CROSS JOIN LATERAL"
        in pg.compile(
            pg.select(Guest).include(Room).into(_GuestRoomsRow).allow_seq_scan(reason="audit")
        ).sql
    )

    # 6. .into(...) collection binding, narrowing, subclass/ambiguous/missing/conflict errors
    class _PayDto(BaseModel):
        payment_id: int
        amount: Decimal

    class _BookingWithDtoList(BaseModel):
        booking_id: int
        payments: list[_PayDto]

    q_dto = pg.select(Booking).include(Payment).into(_BookingWithDtoList)
    sql_dto = pg.compile(q_dto).sql
    assert "jsonb_build_array(payment.payment_id, cast(payment.amount AS TEXT))" in sql_dto
    assert "_inc_payment.items" in sql_dto

    class _BookingWithSubTable(BaseModel):
        booking_id: int
        transfers: list[Payment]

    q_sub = pg.select(Booking).include(BankTransfer).into(_BookingWithSubTable)
    sql_sub = pg.compile(q_sub).sql
    assert "_inc_payment.items" in sql_sub
    assert "payment.payment_method_type_id = $1" in sql_sub

    class _BookingWithTuple(BaseModel):
        booking_id: int
        payments: tuple[Payment, ...]

    assert (
        "_inc_payment.items"
        in pg.compile(pg.select(Booking).include(Payment).into(_BookingWithTuple)).sql
    )
    assert (
        "_inc_payments.items"
        in pg.compile(
            pg.select(Booking).include(Payment, alias="payments").into(_BookingWithTuple)
        ).sql
    )

    # Scalar array column on DoorEvent (`tags: list[str]`) is NOT treated as nested include
    class _DoorFlat(BaseModel):
        door_event_id: int
        tags: list[str]

    assert "door_event_id, tags" in pg.compile(pg.select(DoorEvent).into(_DoorFlat)).sql

    # Missing include errors
    with pytest.raises(pg.QueryBuildError, match=r"does not match any \.include"):
        pg.select(Booking).into(_BookingWithTuple)
    with pytest.raises(pg.QueryBuildError, match=r"does not match any \.include"):
        pg.select(Booking).into(_BookingWithDtoList)

    # Wrong table class matched by name
    class _WrongType(BaseModel):
        booking_id: int
        payments: list[Guest]

    with pytest.raises(pg.QueryBuildError, match="which is not a Guest"):
        pg.select(Booking).include(Payment, alias="payments").into(_WrongType)

    # Ambiguous includes
    class _AmbigTbl(BaseModel):
        booking_id: int
        items: list[Payment]

    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple includes"):
        (
            pg.select(Booking)
            .include(Payment, alias="p1")
            .include(Payment, alias="p2")
            .into(_AmbigTbl)
        )

    # Bad DTO field on included child
    class _BadPayDto(BaseModel):
        payment_id: int
        missing_col: str

    class _BookingBadDto(BaseModel):
        booking_id: int
        payments: list[_BadPayDto]

    with pytest.raises(pg.QueryBuildError, match="do not exist on Payment"):
        pg.select(Booking).include(Payment, alias="payments").into(_BookingBadDto)

    # Conflicting projections on same include
    class _OtherPayDto(BaseModel):
        payment_id: int

    class _ConflictProj(BaseModel):
        booking_id: int
        a: list[_PayDto]
        b: list[_OtherPayDto]

    with pytest.raises(pg.QueryBuildError, match="conflicting projections"):
        pg.select(Booking).include(Payment).into(_ConflictProj)

    # numeric[] cast inside jsonb_build_array
    monkeypatch.setattr(Payment.amount, "pg_type", "numeric(10,2)[]")
    row_sql = pg.compile(pg.select(Booking).include(Payment).into(_BookingPaymentsRow)).sql
    assert "cast(payment.amount AS TEXT[])" in row_sql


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
        pg.select(Booking)
        .columns(Booking.booking_id, Booking.booking_status_type_id)
        .include(Charge, alias="charges")
        .into(_BookingProjectedDto)
    )
    sql_cols_first = pg.compile(q_cols_first).sql
    assert (
        "booking.booking_id, booking.booking_status_type_id, _inc_charges.items" in sql_cols_first
    )
    assert "jsonb_build_array(charge.charge_id, cast(charge.amount AS TEXT))" in sql_cols_first
    assert "charge.description" not in sql_cols_first

    plan = getattr(hydration_target(q_cols_first), "__pg_nested_plan__", None)
    assert plan is not None
    # Scalar leaf for booking_status_type_id carries BookingStatusType + non-null post-process
    assert plan[5][1] == (
        "booking_status_type_id",
        (
            1,
            BookingStatusType,
            None,
            True,
            False,
            None,
            "_BookingProjectedDto.booking_status_type_id",
        ),
    )

    # Order 2: .include(...) before .columns(...).into(...)
    q_inc_first = (
        pg.select(Booking)
        .include(Charge, alias="charges")
        .columns(Booking.booking_id, Booking.booking_status_type_id)
        .into(_BookingProjectedDto)
    )
    assert pg.compile(q_inc_first).sql == sql_cols_first

    # SelectedExprs + aliased Table + joined Table + scalar subquery (search_path rebuild)
    d_alias = Dormitory.alias("d")
    sub_cnt = pg.subquery(
        pg.select(Room).columns(pg.count()).where(Room.dormitory_id == d_alias.dormitory_id)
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
        pg.select(d_alias)
        .join(r_alias)
        .columns(
            d_alias.dormitory_id,
            d_alias.name.alias("dorm_title"),
            r_alias.name.alias("region_name"),
            sub_cnt.alias("room_total"),
        )
        .include(Room, alias="rooms")
        .into(_DormExprDto)
    )
    sql_exprs = pg.compile(q_exprs, search_path="core").sql
    assert "_inc_rooms.items" in sql_exprs
    assert "AS dorm_title" in sql_exprs
    assert "AS region_name" in sql_exprs

    # SelectedExprs without subqueries + unaliased join + CTE join
    reg_cte = pg.cte("reg_cte", pg.select(Region).columns(Region.region_id))

    @dataclass(frozen=True, slots=True)
    class _DormSimpleExprDto:
        dormitory_id: int
        dorm_title: str
        rooms: list[Room]

    q_simple_expr = (
        pg.select(Dormitory)
        .join(Region)
        .join_cte(reg_cte, Dormitory.region_id, reg_cte[Region.region_id])
        .columns(Dormitory.dormitory_id, Dormitory.name.alias("dorm_title"))
        .include(Room, alias="rooms")
        .into(_DormSimpleExprDto)
    )
    assert "_inc_rooms.items" in pg.compile(q_simple_expr).sql

    # Exact 1-to-1 parity error guardrails
    with pytest.raises(pg.QueryBuildError, match=r"requires \.alias\(\.\.\.\)"):
        (
            pg.select(Dormitory)
            .columns(Dormitory.dormitory_id, pg.func("upper", Dormitory.name))
            .include(Room, alias="rooms")
            .into(_DormSimpleExprDto)
        )

    with pytest.raises(pg.QueryBuildError, match="Duplicate projected column name"):
        (
            pg.select(Dormitory)
            .join(Region)
            .columns(Dormitory.name, Region.name)
            .include(Room, alias="rooms")
            .into(_DormSimpleExprDto)
        )

    @dataclass(frozen=True, slots=True)
    class _ExtraDto:
        booking_id: int
        booking_status_type_id: BookingStatusType
        ghost_field: str
        charges: list[_ChargeBrief]

    with pytest.raises(pg.QueryBuildError, match="ghost_field"):
        (
            pg.select(Booking)
            .columns(Booking.booking_id, Booking.booking_status_type_id)
            .include(Charge, alias="charges")
            .into(_ExtraDto)
        )

    @dataclass(frozen=True, slots=True)
    class _MissingProjDto:
        booking_id: int
        charges: list[_ChargeBrief]

    with pytest.raises(
        pg.QueryBuildError, match="Projected column\\(s\\) \\['booking_status_type_id'\\]"
    ):
        (
            pg.select(Booking)
            .columns(Booking.booking_id, Booking.booking_status_type_id)
            .include(Charge, alias="charges")
            .into(_MissingProjDto)
        )

    @dataclass(frozen=True, slots=True)
    class _MissingIncDto:
        booking_id: int
        booking_status_type_id: BookingStatusType

    with pytest.raises(
        pg.QueryBuildError, match=r"Select\.include\(\.\.\.\) alias\(es\) \['charges'\]"
    ):
        (
            pg.select(Booking)
            .columns(Booking.booking_id, Booking.booking_status_type_id)
            .include(Charge, alias="charges")
            .into(_MissingIncDto)
        )

    @dataclass(frozen=True, slots=True)
    class _CollideDto:
        booking_id: int
        charges: list[_ChargeBrief]

    with pytest.raises(pg.QueryBuildError, match="collides between"):
        (
            pg.select(Booking)
            .columns(Booking.booking_id, Booking.reference_code.alias("charges"))
            .include(Charge, alias="charges")
            .into(_CollideDto)
        )
