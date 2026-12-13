from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Annotated, NamedTuple, Optional

import pytest
from pydantic import BaseModel

import pgdorm as pg
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingGuest,
    BookingStatusType,
    CardPayment,
    Charge,
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
    Task,
)


@dataclass(frozen=True, slots=True)
class _RegionCard:
    region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormCard:
    dormitory_id: int
    name: str
    region: _RegionCard


class _GuestNT(NamedTuple):
    guest_id: int
    first_name: str


class _PaymentBM(BaseModel):
    payment_id: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class _StaySummary:
    booking_id: int
    guest: _GuestNT
    dormitory: _DormCard
    payment: _PaymentBM | None


def test_nested_multi_hop_and_left_join_sql_compilation() -> None:
    q = (
        pg.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Region)
        .join(Payment, kind=pg.enums.JoinKind.LEFT)
        .into(_StaySummary)
    )
    compiled = pg.compile(q)
    assert "booking.booking_id" in compiled.sql
    assert "guest.guest_id" in compiled.sql
    assert "dormitory.dormitory_id" in compiled.sql
    assert "region.region_id" in compiled.sql
    assert "payment.amount" in compiled.sql
    assert "guest.email" not in compiled.sql
    assert "booking.reference_code" not in compiled.sql


def test_nested_alias_matching_and_column_coverage_matching() -> None:
    Lead = Guest.alias("lead")
    Companion = Guest.alias("companion")

    @dataclass(frozen=True, slots=True)
    class _PartyCard:
        booking_id: int
        lead: _GuestNT
        companion: Optional[_GuestNT]  # noqa: UP045

    q_party = (
        pg.select(Booking)
        .join(Lead, via=Booking.primary_guest_id)
        .join(BookingGuest, via=BookingGuest.booking_id)
        .join(Companion, via=BookingGuest.guest_id, kind=pg.enums.JoinKind.LEFT)
        .into(_PartyCard)
    )
    sql = pg.compile(q_party).sql
    assert "lead.guest_id" in sql
    assert "companion.guest_id" in sql

    @dataclass(frozen=True, slots=True)
    class _ByColsCard:
        booking_id: int
        visitor: _GuestNT
        email: str
        reference_code: str | None  # a scalar union is never mistaken for a nested row model

    q_by_cols = pg.select(Booking).join(Guest).into(_ByColsCard)
    sql_cols = pg.compile(q_by_cols).sql
    assert "guest.guest_id" in sql_cols
    assert "guest.email" in sql_cols


def test_nested_into_error_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _MissingJoin:
        booking_id: int
        guest: _GuestNT

    with pytest.raises(pg.QueryBuildError, match="does not match any joined table"):
        pg.select(Booking).into(_MissingJoin)

    @dataclass(frozen=True, slots=True)
    class _NonOptionalLeft:
        booking_id: int
        payment: _PaymentBM

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as _PaymentBM \| None"):
        pg.select(Booking).join(Payment, kind=pg.enums.JoinKind.LEFT).into(_NonOptionalLeft)

    @dataclass(frozen=True, slots=True)
    class _AmbiguousScalar:
        booking_id: int
        name: str

    # Both dormitory.name and region.name could fill `name`.
    with pytest.raises(pg.QueryBuildError, match="is ambiguous across joined tables"):
        pg.select(Booking).join(Dormitory).join(Region).into(_AmbiguousScalar)

    @dataclass(frozen=True, slots=True)
    class _MissingScalar:
        booking_id: int
        nonexistent: str

    with pytest.raises(pg.QueryBuildError, match="does not exist on Booking"):
        pg.select(Booking).join(Guest).into(_MissingScalar)

    @dataclass(frozen=True, slots=True)
    class _NameOnly:
        name: str

    @dataclass(frozen=True, slots=True)
    class _AmbiguousNestedByCols:
        booking_id: int
        thing: _NameOnly

    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple joined tables"):
        pg.select(Booking).join(Dormitory).join(Region).into(_AmbiguousNestedByCols)

    @dataclass(frozen=True, slots=True)
    class _EmptyNested:
        pass

    @dataclass(frozen=True, slots=True)
    class _WithEmpty:
        booking_id: int
        missing_empty: _EmptyNested

    with pytest.raises(pg.QueryBuildError, match="does not match any joined table"):
        pg.select(Booking).join(Guest).into(_WithEmpty)

    Lead1 = Guest.alias("lead")
    Lead2 = Guest.alias("lead")

    # A repeated alias is rejected at join time, before into() could map it ambiguously.
    with pytest.raises(pg.QueryBuildError, match="'lead' is already part of this query"):
        (
            pg.select(Booking)
            .join(Lead1, via=Booking.primary_guest_id)
            .join(BookingGuest, via=BookingGuest.booking_id)
            .join(Lead2, via=BookingGuest.guest_id)
        )

    @dataclass(frozen=True, slots=True)
    class _TableNamedCard:
        booking_id: int
        guest: _GuestNT

    # The plain join and the aliased join both answer to the table name `guest`.
    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple joined tables"):
        (
            pg.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(BookingGuest, via=BookingGuest.booking_id)
            .join(Guest.alias("companion"), via=BookingGuest.guest_id)
            .into(_TableNamedCard)
        )

    @dataclass(frozen=True, slots=True)
    class _TableTypedField:
        booking_id: int
        guest: Guest

    table_sql = pg.compile(pg.select(Booking).join(Guest).into(_TableTypedField)).sql
    assert "booking.booking_id" in table_sql
    assert "guest.guest_id" in table_sql
    assert "guest.email" in table_sql

    @dataclass(frozen=True, slots=True)
    class _UnjoinedTableField:
        booking_id: int
        dormitory: Dormitory

    with pytest.raises(pg.QueryBuildError, match="does not match any FROM/JOIN table"):
        pg.select(Booking).join(Guest).into(_UnjoinedTableField)

    @dataclass(frozen=True, slots=True)
    class _BadChildDto:
        guest_id: int
        no_such_col: str

    @dataclass(frozen=True, slots=True)
    class _ParentWithBadChild:
        booking_id: int
        guest: _BadChildDto

    with pytest.raises(pg.QueryBuildError, match="does not exist on Guest"):
        pg.select(Booking).join(Guest).into(_ParentWithBadChild)


def test_right_and_full_join_into_propagate_nullability_to_root_and_prior_joins() -> None:
    @dataclass(frozen=True, slots=True)
    class _RightWithRequiredRoot:
        booking_id: int
        payment: _PaymentBM

    with pytest.raises(pg.QueryBuildError, match=r"targets an outer-joined table.*optional"):
        pg.select(Booking).join(Payment, kind=pg.enums.JoinKind.RIGHT).into(_RightWithRequiredRoot)

    @dataclass(frozen=True, slots=True)
    class _RightWithOptionalRoot:
        booking_id: Annotated[int | None, "nullable via RIGHT JOIN"]
        payment: _PaymentBM

    q_right = (
        pg.select(Booking).join(Payment, kind=pg.enums.JoinKind.RIGHT).into(_RightWithOptionalRoot)
    )
    sql_right = pg.compile(q_right).sql
    assert "booking.booking_id" in sql_right
    assert "payment.payment_id" in sql_right

    @dataclass(frozen=True, slots=True)
    class _RightWithRequiredPriorJoined:
        booking_id: int | None
        guest: _GuestNT
        payment: _PaymentBM

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as _GuestNT \| None"):
        (
            pg.select(Booking)
            .join(Guest)
            .join(Payment, kind=pg.enums.JoinKind.RIGHT)
            .into(_RightWithRequiredPriorJoined)
        )

    @dataclass(frozen=True, slots=True)
    class _FullWithRequiredPriorJoined:
        booking_id: int | None
        guest: _GuestNT
        payment: _PaymentBM | None

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as _GuestNT \| None"):
        (
            pg.select(Booking)
            .join(Guest)
            .join(Payment, kind=pg.enums.JoinKind.FULL)
            .into(_FullWithRequiredPriorJoined)
        )

    @dataclass(frozen=True, slots=True)
    class _FullAllOptional:
        booking_id: int | None
        guest: _GuestNT | None
        payment: _PaymentBM | None

    sql_full = pg.compile(
        pg.select(Booking)
        .join(Guest)
        .join(Payment, kind=pg.enums.JoinKind.FULL)
        .into(_FullAllOptional)
    ).sql
    assert "guest.guest_id" in sql_full
    assert "payment.amount" in sql_full

    @dataclass(frozen=True, slots=True)
    class _LeftFlatRequiredScalar:
        booking_id: int
        email: str

    with pytest.raises(pg.QueryBuildError, match=r"targets an outer-joined table.*optional"):
        pg.select(Booking).join(Guest, kind=pg.enums.JoinKind.LEFT).into(_LeftFlatRequiredScalar)

    @dataclass(frozen=True, slots=True)
    class _LeftFlatOptionalScalar:
        booking_id: int
        email: str | None

    assert (
        "guest.email"
        in pg.compile(
            pg.select(Booking)
            .join(Guest, kind=pg.enums.JoinKind.LEFT)
            .into(_LeftFlatOptionalScalar)
        ).sql
    )

    @dataclass(frozen=True, slots=True)
    class _RightWithObjectRoot:
        booking_id: object
        payment: _PaymentBM

    assert (
        "booking.booking_id"
        in pg.compile(
            pg.select(Booking)
            .join(Payment, kind=pg.enums.JoinKind.RIGHT)
            .into(_RightWithObjectRoot)
        ).sql
    )

    @dataclass(frozen=True, slots=True)
    class _WithCteJoin:
        booking_id: int
        guest: _GuestNT

    paid_cte = pg.cte("paid", pg.select(Payment).columns(Payment.booking_id))
    assert (
        "booking.booking_id"
        in pg.compile(
            pg.select(Booking)
            .join_cte(
                paid_cte,
                Booking.booking_id,
                paid_cte.col("booking_id"),
                kind=pg.enums.JoinKind.LEFT,
            )
            .join(Guest)
            .into(_WithCteJoin)
        ).sql
    )


def test_dataclass_init_false_fields_are_excluded_from_into_projection() -> None:
    @dataclass(frozen=True, slots=True)
    class _GuestCardWithComputed:
        guest_id: int
        first_name: str
        last_name: str
        full_name: str = field(init=False)

        def __post_init__(self) -> None:
            object.__setattr__(self, "full_name", f"{self.first_name} {self.last_name}")

    compiled = pg.compile(pg.select(Guest).into(_GuestCardWithComputed))
    assert "guest_id" in compiled.sql
    assert "first_name" in compiled.sql
    assert "last_name" in compiled.sql
    assert "full_name" not in compiled.sql


def test_nested_table_and_type_table_projections_and_guardrails() -> None:
    Lead = Guest.alias("lead")
    Companion = Guest.alias("companion")

    class _ExtraGuestSlot(NamedTuple):
        companion: Guest | None

    @dataclass(frozen=True, slots=True)
    class _PartyContainer:
        lead: Guest
        extra: _ExtraGuestSlot

    class _BookingDetail(BaseModel):
        booking: Booking
        dormitory: Dormitory
        party: _PartyContainer
        room: Room | None
        status: BookingStatusType

    q = (
        pg.select(Booking)
        .join(Dormitory)
        .join(BookingStatusType)
        .join(Lead, via=Booking.primary_guest_id)
        .left_join(BookingGuest, via=BookingGuest.booking_id)
        .left_join(Companion, via=BookingGuest.guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .into(_BookingDetail)
    )
    sql = pg.compile(q).sql
    assert "booking.booking_id" in sql
    assert "dormitory.code" in sql
    assert "lead.email" in sql
    assert "companion.email" in sql
    assert "room.number" in sql
    assert "booking_status_type.booking_status_type_id" in sql
    # Bridge tables joined only for traversal are omitted from SELECT.
    assert "booking_guest.booking_guest_id" not in sql
    assert "room_assignment.room_id" not in sql

    # Zero-join root Table wrapper, flat TypeTable FK scalar, generic union, and STI/CTI bindings.
    class _BookingWrapper(BaseModel):
        booking: Booking

    assert "reference_code" in pg.compile(pg.select(Booking).into(_BookingWrapper)).sql

    class _FlatStatusScalar(BaseModel):
        booking_id: int
        booking_status_type_id: BookingStatusType
        stay: pg.Range[date] | None

    flat_status_sql = pg.compile(pg.select(Booking).into(_FlatStatusScalar)).sql
    assert "booking_status_type_id" in flat_status_sql
    assert "stay" in flat_status_sql

    class _UnjoinedTypeTableField(BaseModel):
        booking_id: int
        status: BookingStatusType

    with pytest.raises(pg.QueryBuildError, match="does not match any FROM/JOIN table"):
        pg.select(Booking).into(_UnjoinedTypeTableField)

    class _StiParentHolder(BaseModel):
        booking: Booking
        payment: Payment

    sti_sql = pg.compile(pg.select(Booking).join(CardPayment).into(_StiParentHolder)).sql
    assert "payment.card_last4" in sti_sql
    assert "payment.iban" not in sti_sql

    class _StiSubclassByType(BaseModel):
        booking: Booking
        settled: Payment

    sti_sub_sql = pg.compile(pg.select(Booking).join(CardPayment).into(_StiSubclassByType)).sql
    assert "payment.card_last4" in sti_sub_sql

    class _StiNarrowHolder(BaseModel):
        booking: Booking
        card: CardPayment

    with pytest.raises(pg.QueryBuildError, match="does not match any FROM/JOIN table"):
        pg.select(Booking).join(Payment).into(_StiNarrowHolder)

    # Ambiguous subclass match (two STI variants joined without matching field alias).
    cp = CardPayment.alias("cp")
    bt = BankTransfer.alias("bt")
    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple joined tables"):
        (
            pg.select(Booking)
            .join(cp, via=cp.booking_id)
            .join(bt, via=bt.booking_id)
            .into(_StiParentHolder)
        )

    # Alias name points to wrong table type.
    class _WrongAliasType(BaseModel):
        lead: Dormitory

    with pytest.raises(pg.QueryBuildError, match="which is not a Dormitory"):
        pg.select(Booking).join(Lead, via=Booking.primary_guest_id).into(_WrongAliasType)

    # CTI subtype expansion (including aliased subtype parent qualifier) & exact-class Task match.
    CT = CleaningTask.alias("ct")

    class _RoomCleaning(BaseModel):
        room: Room
        cleaning: CleaningTask | None

    cti_sql = pg.compile(pg.select(Room).left_join(CT).into(_RoomCleaning)).sql
    assert "ct.extra_towels" in cti_sql
    assert "ct__task.summary" in cti_sql

    class _RoomBaseTask(BaseModel):
        room: Room
        parent_task: Task | None

    base_task_sql = pg.compile(pg.select(Room).left_join(CleaningTask).into(_RoomBaseTask)).sql
    assert "task.summary" in base_task_sql
    assert "cleaning_task.extra_towels" not in base_task_sql

    # Chained INNER JOIN after LEFT JOIN propagates nullability (UsingJoin, OnJoin, & OnExprJoin),
    # while independent INNER JOIN onto a non-null table stays non-optional even when an earlier
    # outer-joined table happens to share the same USING key column (e.g. BookingGuest.booking_id).
    class _ChainedRequiredRoom(BaseModel):
        booking: Booking
        room: Room

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as Room \| None"):
        pg.select(Booking).left_join(RoomAssignment).join(Room).into(_ChainedRequiredRoom)

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as Room \| None"):
        (
            pg.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=RoomAssignment.room_id == Room.room_id)
            .into(_ChainedRequiredRoom)
        )

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as Room \| None"):
        (
            pg.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=Room.room_id == RoomAssignment.room_id)
            .into(_ChainedRequiredRoom)
        )

    class _ChainedOptionalRoom(BaseModel):
        booking: Booking
        room: Room | None

    assert (
        "room.number"
        in pg.compile(
            pg.select(Booking)
            .left_join(RoomAssignment)
            .join(Room, on=RoomAssignment.room_id == Room.room_id)
            .into(_ChainedOptionalRoom)
        ).sql
    )

    class _BookingWithCharge(BaseModel):
        booking: Booking
        charge: Charge

    charge_sql = pg.compile(
        pg.select(Booking).left_join(BookingGuest).join(Charge).into(_BookingWithCharge)
    ).sql
    assert "charge.amount" in charge_sql

    class _ChainedRequiredCompanion(BaseModel):
        booking: Booking
        companion: Guest

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as Guest \| None"):
        (
            pg.select(Booking)
            .left_join(BookingGuest, via=BookingGuest.booking_id)
            .join(Companion, via=BookingGuest.guest_id)
            .into(_ChainedRequiredCompanion)
        )

    class _IndependentInnerDorm(BaseModel):
        booking: Booking
        dormitory: Dormitory

    indep_sql = pg.compile(
        pg.select(Booking)
        .left_join(RoomAssignment)
        .join(Dormitory)
        .join(Region, on=Region.region_id == Dormitory.region_id)
        .into(_IndependentInnerDorm)
    ).sql
    assert "dormitory.dormitory_id" in indep_sql

    # Non-optional Table nested under a nullable bound DTO raises QueryBuildError.
    class _DormWithRequiredRegion(BaseModel):
        code: str
        region: Region

    class _BookingWithOptDorm(BaseModel):
        reference_code: str
        dormitory: _DormWithRequiredRegion | None

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as Region \| None"):
        (
            pg.select(Booking)
            .left_join(Dormitory)
            .join(Region, on=Region.region_id == Dormitory.region_id)
            .into(_BookingWithOptDorm)
        )

    # Returning.into(Model) narrows RETURNING columns and supports nested Table wrappers.
    class _NoteOut(BaseModel):
        front_desk_note_id: int
        message: str

    ins_note = (
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Desk open"))
        .returning(FrontDeskNote)
        .into(_NoteOut)
    )
    ins_note_sql = pg.compile(ins_note).sql
    assert "RETURNING front_desk_note_id, message" in ins_note_sql
    assert "xmin" not in ins_note_sql

    class _GuestWrap(BaseModel):
        guest: Guest

    ins_wrap = (
        pg.insert(Guest)
        .values(Guest(email="w@dorm.pt", first_name="W", last_name="Herd"))
        .returning(Guest)
        .into(_GuestWrap)
    )
    ins_wrap_sql = pg.compile(ins_wrap).sql
    assert "RETURNING guest_id," in ins_wrap_sql
    assert "email" in ins_wrap_sql

    # Explicit column returning preserves columns unchanged.
    ins_explicit = (
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Explicit"))
        .returning(FrontDeskNote.front_desk_note_id, FrontDeskNote.message)
        .into(_NoteOut)
    )
    assert "RETURNING front_desk_note_id, message" in pg.compile(ins_explicit).sql
