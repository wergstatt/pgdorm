from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, NamedTuple, Optional

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from tests.test_support.dorm import (
    Booking,
    BookingGuest,
    Dormitory,
    Guest,
    Payment,
    Region,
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
        pgd.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Region)
        .join(Payment, kind=pgd.enums.JoinKind.LEFT)
        .into(_StaySummary)
    )
    compiled = pgd.compile(q)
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
        companion: Optional[_GuestNT]  # noqa: UP045 — tests typing.Optional[T] hydration

    q_party = (
        pgd.select(Booking)
        .join(Lead, via=Booking.primary_guest_id)
        .join(BookingGuest, via=BookingGuest.booking_id)
        .join(Companion, via=BookingGuest.guest_id, kind=pgd.enums.JoinKind.LEFT)
        .into(_PartyCard)
    )
    sql = pgd.compile(q_party).sql
    assert "lead.guest_id" in sql
    assert "companion.guest_id" in sql

    @dataclass(frozen=True, slots=True)
    class _ByColsCard:
        booking_id: int
        visitor: _GuestNT
        email: str
        reference_code: str | None  # a scalar union is never mistaken for a nested row model

    q_by_cols = pgd.select(Booking).join(Guest).into(_ByColsCard)
    sql_cols = pgd.compile(q_by_cols).sql
    assert "guest.guest_id" in sql_cols
    assert "guest.email" in sql_cols


def test_nested_into_error_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _MissingJoin:
        booking_id: int
        guest: _GuestNT

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any joined table"):
        pgd.select(Booking).into(_MissingJoin)

    @dataclass(frozen=True, slots=True)
    class _NonOptionalLeft:
        booking_id: int
        payment: _PaymentBM

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as _PaymentBM \| None"):
        pgd.select(Booking).join(Payment, kind=pgd.enums.JoinKind.LEFT).into(_NonOptionalLeft)

    @dataclass(frozen=True, slots=True)
    class _AmbiguousScalar:
        booking_id: int
        name: str

    # Both dormitory.name and region.name could fill `name`.
    with pytest.raises(pgd.errors.QueryBuildError, match="is ambiguous across joined tables"):
        pgd.select(Booking).join(Dormitory).join(Region).into(_AmbiguousScalar)

    @dataclass(frozen=True, slots=True)
    class _MissingScalar:
        booking_id: int
        nonexistent: str

    with pytest.raises(pgd.errors.QueryBuildError, match="does not exist on Booking"):
        pgd.select(Booking).join(Guest).into(_MissingScalar)

    @dataclass(frozen=True, slots=True)
    class _NameOnly:
        name: str

    @dataclass(frozen=True, slots=True)
    class _AmbiguousNestedByCols:
        booking_id: int
        thing: _NameOnly

    with pytest.raises(
        pgd.errors.QueryBuildError, match="ambiguously matches multiple joined tables"
    ):
        pgd.select(Booking).join(Dormitory).join(Region).into(_AmbiguousNestedByCols)

    @dataclass(frozen=True, slots=True)
    class _EmptyNested:
        pass

    @dataclass(frozen=True, slots=True)
    class _WithEmpty:
        booking_id: int
        missing_empty: _EmptyNested

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any joined table"):
        pgd.select(Booking).join(Guest).into(_WithEmpty)

    Lead1 = Guest.alias("lead")
    Lead2 = Guest.alias("lead")

    # A repeated alias is rejected at join time, before into() could map it ambiguously.
    with pytest.raises(pgd.errors.QueryBuildError, match="'lead' is already part of this query"):
        (
            pgd.select(Booking)
            .join(Lead1, via=Booking.primary_guest_id)
            .join(BookingGuest, via=BookingGuest.booking_id)
            .join(Lead2, via=BookingGuest.guest_id)
        )

    @dataclass(frozen=True, slots=True)
    class _TableNamedCard:
        booking_id: int
        guest: _GuestNT

    # The plain join and the aliased join both answer to the table name `guest`.
    with pytest.raises(
        pgd.errors.QueryBuildError, match="ambiguously matches multiple joined tables"
    ):
        (
            pgd.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(BookingGuest, via=BookingGuest.booking_id)
            .join(Guest.alias("companion"), via=BookingGuest.guest_id)
            .into(_TableNamedCard)
        )

    @dataclass(frozen=True, slots=True)
    class _TableTypedField:
        booking_id: int
        guest: Guest

    table_sql = pgd.compile(pgd.select(Booking).join(Guest).into(_TableTypedField)).sql
    assert "booking.booking_id" in table_sql
    assert "guest.guest_id" in table_sql
    assert "guest.email" in table_sql

    @dataclass(frozen=True, slots=True)
    class _UnjoinedTableField:
        booking_id: int
        dormitory: Dormitory

    with pytest.raises(pgd.errors.QueryBuildError, match="does not match any FROM/JOIN table"):
        pgd.select(Booking).join(Guest).into(_UnjoinedTableField)

    @dataclass(frozen=True, slots=True)
    class _BadChildDto:
        guest_id: int
        no_such_col: str

    @dataclass(frozen=True, slots=True)
    class _ParentWithBadChild:
        booking_id: int
        guest: _BadChildDto

    with pytest.raises(pgd.errors.QueryBuildError, match="does not exist on Guest"):
        pgd.select(Booking).join(Guest).into(_ParentWithBadChild)


def test_right_and_full_join_into_propagate_nullability_to_root_and_prior_joins() -> None:
    @dataclass(frozen=True, slots=True)
    class _RightWithRequiredRoot:
        booking_id: int
        payment: _PaymentBM

    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"targets an outer-joined table.*optional"
    ):
        pgd.select(Booking).join(Payment, kind=pgd.enums.JoinKind.RIGHT).into(
            _RightWithRequiredRoot
        )

    @dataclass(frozen=True, slots=True)
    class _RightWithOptionalRoot:
        booking_id: Annotated[int | None, "nullable via RIGHT JOIN"]
        payment: _PaymentBM

    q_right = (
        pgd.select(Booking)
        .join(Payment, kind=pgd.enums.JoinKind.RIGHT)
        .into(_RightWithOptionalRoot)
    )
    sql_right = pgd.compile(q_right).sql
    assert "booking.booking_id" in sql_right
    assert "payment.payment_id" in sql_right

    @dataclass(frozen=True, slots=True)
    class _RightWithRequiredPriorJoined:
        booking_id: int | None
        guest: _GuestNT
        payment: _PaymentBM

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as _GuestNT \| None"):
        (
            pgd.select(Booking)
            .join(Guest)
            .join(Payment, kind=pgd.enums.JoinKind.RIGHT)
            .into(_RightWithRequiredPriorJoined)
        )

    @dataclass(frozen=True, slots=True)
    class _FullWithRequiredPriorJoined:
        booking_id: int | None
        guest: _GuestNT
        payment: _PaymentBM | None

    with pytest.raises(pgd.errors.QueryBuildError, match=r"must be typed as _GuestNT \| None"):
        (
            pgd.select(Booking)
            .join(Guest)
            .join(Payment, kind=pgd.enums.JoinKind.FULL)
            .into(_FullWithRequiredPriorJoined)
        )

    @dataclass(frozen=True, slots=True)
    class _FullAllOptional:
        booking_id: int | None
        guest: _GuestNT | None
        payment: _PaymentBM | None

    sql_full = pgd.compile(
        pgd.select(Booking)
        .join(Guest)
        .join(Payment, kind=pgd.enums.JoinKind.FULL)
        .into(_FullAllOptional)
    ).sql
    assert "guest.guest_id" in sql_full
    assert "payment.amount" in sql_full

    @dataclass(frozen=True, slots=True)
    class _LeftFlatRequiredScalar:
        booking_id: int
        email: str

    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"targets an outer-joined table.*optional"
    ):
        pgd.select(Booking).join(Guest, kind=pgd.enums.JoinKind.LEFT).into(_LeftFlatRequiredScalar)

    @dataclass(frozen=True, slots=True)
    class _LeftFlatOptionalScalar:
        booking_id: int
        email: str | None

    assert (
        "guest.email"
        in pgd.compile(
            pgd.select(Booking)
            .join(Guest, kind=pgd.enums.JoinKind.LEFT)
            .into(_LeftFlatOptionalScalar)
        ).sql
    )

    @dataclass(frozen=True, slots=True)
    class _RightWithObjectRoot:
        booking_id: object
        payment: _PaymentBM

    assert (
        "booking.booking_id"
        in pgd.compile(
            pgd.select(Booking)
            .join(Payment, kind=pgd.enums.JoinKind.RIGHT)
            .into(_RightWithObjectRoot)
        ).sql
    )

    @dataclass(frozen=True, slots=True)
    class _WithCteJoin:
        booking_id: int
        guest: _GuestNT

    paid_cte = pgd.cte("paid", pgd.select(Payment).columns(Payment.booking_id))
    assert (
        "booking.booking_id"
        in pgd.compile(
            pgd.select(Booking)
            .join_cte(
                paid_cte,
                Booking.booking_id,
                paid_cte[Payment.booking_id],
                kind=pgd.enums.JoinKind.LEFT,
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

    compiled = pgd.compile(pgd.select(Guest).into(_GuestCardWithComputed))
    assert "guest_id" in compiled.sql
    assert "first_name" in compiled.sql
    assert "last_name" in compiled.sql
    assert "full_name" not in compiled.sql
