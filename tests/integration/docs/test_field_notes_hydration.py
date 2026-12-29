"""Live PostgreSQL 18 verification for Field Note 3 (Nested .into(), split_load & pool.json)."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    Payment,
    Region,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _RegionDto:
    region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormDto:
    dormitory_id: int
    code: str
    region: _RegionDto | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestDto:
    guest_id: int
    full_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayBoardDto:
    booking_id: int
    reference_code: str
    guest: _GuestDto
    dormitory: _DormDto


@dataclass(frozen=True, kw_only=True, slots=True)
class _ChargeDto:
    charge_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _PaymentDto:
    payment_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingWithFolioDto:
    booking_id: int
    reference_code: str
    charges: list[_ChargeDto]
    payments: list[_PaymentDto]


@pytest.mark.pg(">=18")
async def test_field_note_nested_hydration_and_include(dorm_db: TestDB) -> None:
    iberia = await dorm_db.one(
        pgd.insert(Region).values(Region(code="IBE", name="Iberia")).returning(Region)
    )
    lis = await dorm_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
                region_id=iberia.region_id,
            )
        )
        .returning(Dormitory)
    )
    pop_up = await dorm_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="POP",
                name="Pop-Up",
                city="Faro",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2026, 6, 1),
            )
        )
        .returning(Dormitory)
    )
    jumbo, pip = await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari"),
                Guest(email="pip@borneo.org", first_name="Pip", last_name="Kinabatangan"),
            ],
        ).returning(Guest)
    )
    s1, s2 = await dorm_db.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lis.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 11, 1), upper=date(2026, 11, 4)),
                    reference_code="NH-01",
                ),
                Booking(
                    dormitory_id=pop_up.dormitory_id,
                    primary_guest_id=pip.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 11, 2), upper=date(2026, 11, 3)),
                    reference_code="NH-02",
                ),
            ],
        ).returning(Booking)
    )
    await dorm_db.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=s1.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Suite",
                    quantity=1,
                    unit_price=Decimal("180.00"),
                ),
                Charge(
                    booking_id=s1.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Mud spa",
                    quantity=1,
                    unit_price=Decimal("45.00"),
                ),
                Charge(
                    booking_id=s1.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Peanuts",
                    quantity=1,
                    unit_price=Decimal("30.00"),
                ),
                Charge(
                    booking_id=s2.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Pod",
                    quantity=1,
                    unit_price=Decimal("90.00"),
                ),
            ],
        )
    )
    await dorm_db.execute(
        pgd.insert_many(
            CardPayment,
            [
                CardPayment(booking_id=s1.booking_id, amount=Decimal("100.00"), card_last4="4242"),
                CardPayment(booking_id=s1.booking_id, amount=Decimal("155.00"), card_last4="4242"),
            ],
        )
    )

    # 1. Explicit multi-hop nested .into() in 1 RTT with NULL-safe LEFT JOIN sub-DTO.
    async with dorm_db.trace() as tr_nested:
        board = await dorm_db.all(
            pgd.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(Dormitory)
            .join(Region, kind=pgd.enums.JoinKind.LEFT)
            .order_by(Booking.reference_code.asc())
            .into(_StayBoardDto)
        )
    assert tr_nested.rtts == 1
    assert len(board) == 2
    assert board[0].dormitory.region == _RegionDto(region_id=iberia.region_id, name="Iberia")
    assert board[1].dormitory.region is None
    assert not hasattr(board[0], "__dict__")

    # 2. Naive multi-1:N JOIN produces 3 x 2 = 6 Cartesian rows.
    cartesian = await dorm_db.all(
        pgd.select(Booking)
        .join(Charge)
        .join(Payment)
        .columns(Booking.reference_code, Charge.charge_id, Payment.payment_id)
        .where(Booking.reference_code == "NH-01")
    )
    assert len(cartesian) == 6

    # 3. Select.include() avoids Cartesian multiplication in 1 RTT.
    async with dorm_db.trace() as tr_inc:
        folios = await dorm_db.all(
            pgd.select(Booking)
            .include(pgd.include(Charge, alias="charges", order_by=(Charge.charge_id.asc(),)))
            .include(pgd.include(Payment, alias="payments", order_by=(Payment.payment_id.asc(),)))
            .order_by(Booking.reference_code.asc())
            .into(_BookingWithFolioDto)
        )
    assert tr_inc.rtts == 1
    assert len(folios[0].charges) == 3
    assert len(folios[0].payments) == 2
    assert len(folios[1].payments) == 0

    # 4. pool.json() serializes directly in PostgreSQL in 1 RTT.
    async with dorm_db.trace() as tr_json:
        raw_json = await dorm_db.json(
            pgd.select(Booking)
            .columns(Booking.reference_code)
            .order_by(Booking.reference_code.asc())
        )
    assert tr_json.rtts == 1
    assert isinstance(raw_json, bytes)
    assert json.loads(raw_json) == [{"reference_code": "NH-01"}, {"reference_code": "NH-02"}]
