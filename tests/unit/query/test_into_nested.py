from dataclasses import dataclass
from typing import NamedTuple, Optional

import pytest
from pydantic import BaseModel

import pgdorm as pg


class NestedRegion(pg.Table):
    nested_region_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()


class NestedDorm(pg.Table):
    nested_dorm_id: pg.Col[int] = pg.pk(default=pg.identity())
    nested_region_id: pg.Col[int] = pg.fk(
        NestedRegion.nested_region_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    name: pg.Col[str] = pg.col()


class NestedGuest(pg.Table):
    nested_guest_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    email: pg.Col[str] = pg.col()


class NestedBooking(pg.Table):
    nested_booking_id: pg.Col[int] = pg.pk(default=pg.identity())
    nested_guest_id: pg.Col[int] = pg.fk(
        NestedGuest.nested_guest_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    nested_dorm_id: pg.Col[int] = pg.fk(
        NestedDorm.nested_dorm_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    nights: pg.Col[int] = pg.col()


class NestedPayment(pg.Table):
    nested_payment_id: pg.Col[int] = pg.pk(default=pg.identity())
    nested_booking_id: pg.Col[int] = pg.fk(
        NestedBooking.nested_booking_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    amount_cents: pg.Col[int] = pg.col()


class NestedMessage(pg.Table):
    nested_message_id: pg.Col[int] = pg.pk(default=pg.identity())
    sender_nested_guest_id: pg.Col[int] = pg.fk(
        NestedGuest.nested_guest_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    recipient_nested_guest_id: pg.Col[int] = pg.fk(
        NestedGuest.nested_guest_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    body: pg.Col[str] = pg.col()


@dataclass(frozen=True, slots=True)
class _RegionCard:
    nested_region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormCard:
    nested_dorm_id: int
    name: str
    nested_region: _RegionCard


class _GuestNT(NamedTuple):
    nested_guest_id: int
    name: str


class _PaymentBM(BaseModel):
    nested_payment_id: int
    amount_cents: int


@dataclass(frozen=True, slots=True)
class _StaySummary:
    nested_booking_id: int
    nested_guest: _GuestNT
    nested_dorm: _DormCard
    nested_payment: _PaymentBM | None


def test_nested_multi_hop_and_left_join_sql_compilation() -> None:
    q = (
        pg.select(NestedBooking)
        .join(NestedGuest)
        .join(NestedDorm)
        .join(NestedRegion)
        .join(NestedPayment, kind=pg.enums.JoinKind.LEFT)
        .into(_StaySummary)
    )
    compiled = pg.compile(q)
    assert "nested_booking.nested_booking_id" in compiled.sql
    assert "nested_guest.nested_guest_id" in compiled.sql
    assert "nested_dorm.nested_dorm_id" in compiled.sql
    assert "nested_region.nested_region_id" in compiled.sql
    assert "nested_payment.amount_cents" in compiled.sql
    assert '"email"' not in compiled.sql
    assert '"nights"' not in compiled.sql


def test_nested_alias_matching_and_column_coverage_matching() -> None:
    Sender = NestedGuest.alias("sender")
    Recipient = NestedGuest.alias("recipient")

    @dataclass(frozen=True, slots=True)
    class _MsgCard:
        nested_message_id: int
        sender: _GuestNT
        recipient: Optional[_GuestNT]  # noqa: UP045

    q_msg = (
        pg.select(NestedMessage)
        .join(Sender, via=NestedMessage.sender_nested_guest_id)
        .join(Recipient, via=NestedMessage.recipient_nested_guest_id, kind=pg.enums.JoinKind.LEFT)
        .into(_MsgCard)
    )
    sql = pg.compile(q_msg).sql
    assert "sender.nested_guest_id" in sql
    assert "recipient.nested_guest_id" in sql

    @dataclass(frozen=True, slots=True)
    class _ByColsCard:
        nested_booking_id: int
        visitor: _GuestNT
        email: str
        nights: int | str

    q_by_cols = pg.select(NestedBooking).join(NestedGuest).into(_ByColsCard)
    sql_cols = pg.compile(q_by_cols).sql
    assert "nested_guest.nested_guest_id" in sql_cols
    assert "nested_guest.email" in sql_cols


def test_nested_into_error_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _MissingJoin:
        nested_booking_id: int
        nested_guest: _GuestNT

    with pytest.raises(pg.QueryBuildError, match="does not match any joined table"):
        pg.select(NestedBooking).into(_MissingJoin)

    @dataclass(frozen=True, slots=True)
    class _NonOptionalLeft:
        nested_booking_id: int
        nested_payment: _PaymentBM

    with pytest.raises(pg.QueryBuildError, match=r"must be typed as _PaymentBM \| None"):
        pg.select(NestedBooking).join(NestedPayment, kind=pg.enums.JoinKind.LEFT).into(
            _NonOptionalLeft
        )

    @dataclass(frozen=True, slots=True)
    class _AmbiguousScalar:
        nested_booking_id: int
        name: str

    with pytest.raises(pg.QueryBuildError, match="is ambiguous across joined tables"):
        pg.select(NestedBooking).join(NestedGuest).join(NestedDorm).into(_AmbiguousScalar)

    @dataclass(frozen=True, slots=True)
    class _MissingScalar:
        nested_booking_id: int
        nonexistent: str

    with pytest.raises(pg.QueryBuildError, match="does not exist on NestedBooking"):
        pg.select(NestedBooking).join(NestedGuest).into(_MissingScalar)

    @dataclass(frozen=True, slots=True)
    class _NameOnly:
        name: str

    @dataclass(frozen=True, slots=True)
    class _AmbiguousNestedByCols:
        nested_booking_id: int
        thing: _NameOnly

    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple joined tables"):
        pg.select(NestedBooking).join(NestedGuest).join(NestedDorm).into(_AmbiguousNestedByCols)

    @dataclass(frozen=True, slots=True)
    class _EmptyNested:
        pass

    @dataclass(frozen=True, slots=True)
    class _WithEmpty:
        nested_booking_id: int
        missing_empty: _EmptyNested

    with pytest.raises(pg.QueryBuildError, match="does not match any joined table"):
        pg.select(NestedBooking).join(NestedGuest).into(_WithEmpty)

    Sender1 = NestedGuest.alias("sender")
    Sender2 = NestedGuest.alias("sender")

    # A repeated alias is rejected at join time, before into() could map it ambiguously.
    with pytest.raises(pg.QueryBuildError, match="'sender' is already part of this query"):
        (
            pg.select(NestedMessage)
            .join(Sender1, via=NestedMessage.sender_nested_guest_id)
            .join(Sender2, via=NestedMessage.recipient_nested_guest_id)
        )

    @dataclass(frozen=True, slots=True)
    class _TableNamedCard:
        nested_message_id: int
        nested_guest: _GuestNT

    # The plain join and the aliased join both answer to the table name `nested_guest`.
    with pytest.raises(pg.QueryBuildError, match="ambiguously matches multiple joined tables"):
        (
            pg.select(NestedMessage)
            .join(NestedGuest, via=NestedMessage.sender_nested_guest_id)
            .join(NestedGuest.alias("recipient"), via=NestedMessage.recipient_nested_guest_id)
            .into(_TableNamedCard)
        )

    @dataclass(frozen=True, slots=True)
    class _TableTypedField:
        nested_booking_id: int
        nested_guest: NestedGuest

    with pytest.raises(pg.QueryBuildError, match="does not exist on NestedBooking"):
        pg.select(NestedBooking).join(NestedGuest).into(_TableTypedField)

    @dataclass(frozen=True, slots=True)
    class _BadChildDto:
        nested_guest_id: int
        no_such_col: str

    @dataclass(frozen=True, slots=True)
    class _ParentWithBadChild:
        nested_booking_id: int
        nested_guest: _BadChildDto

    with pytest.raises(pg.QueryBuildError, match="does not exist on NestedGuest"):
        pg.select(NestedBooking).join(NestedGuest).into(_ParentWithBadChild)
