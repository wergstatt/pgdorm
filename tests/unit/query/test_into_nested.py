from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple, Optional

import pytest
from pydantic import BaseModel

import pgdorm as pg
from tests.test_support.dorm import Booking, BookingGuest, Dormitory, Guest, Payment, Region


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

    with pytest.raises(pg.QueryBuildError, match="does not exist on Booking"):
        pg.select(Booking).join(Guest).into(_TableTypedField)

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
