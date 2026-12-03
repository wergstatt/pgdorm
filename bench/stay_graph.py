"""Workload 11: 8-table Elephant Dormitory Stay Graph dataset and verifier."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import IntEnum
from typing import Any

TARGET_REGION_CODES: tuple[str, ...] = ("REG-00", "REG-01")


class LoyaltyTier(IntEnum):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatus(IntEnum):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5
    ESCALATED_STANDARD = 6
    ESCALATED_PRIORITY = 7


class PaymentMethod(IntEnum):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRegionInput:
    code: str
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayDormitoryInput:
    region_idx: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRoomInput:
    dormitory_idx: int
    number: str
    floor: int


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGuestInput:
    first_name: str
    last_name: str
    loyalty_tier_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRoomAssignmentInput:
    booking_idx: int
    room_idx: int
    assigned_label: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayBookingInput:
    guest_idx: int
    reference_code: str
    status_id: int
    nights: int


@dataclass(frozen=True, kw_only=True, slots=True)
class StayChargeInput:
    booking_idx: int
    description: str
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPaymentInput:
    booking_idx: int
    payment_method_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGraphDataset:
    regions: list[StayRegionInput]
    dormitories: list[StayDormitoryInput]
    rooms: list[StayRoomInput]
    guests: list[StayGuestInput]
    assignments: list[StayRoomAssignmentInput]
    bookings: list[StayBookingInput]
    charges: list[StayChargeInput]
    payments: list[StayPaymentInput]


type StayDigestRow = tuple[str, str, str, str, str, int, Decimal, int, Decimal]


def make_stay_graph_dataset(
    *,
    n_regions: int,
    n_dorms: int,
    n_rooms: int,
    n_guests: int,
    n_bookings: int,
    charges_per_booking: int,
    payments_per_booking: int,
) -> StayGraphDataset:
    regions = [
        StayRegionInput(code=f"REG-{i:02d}", name=f"Savanna Sector {i}") for i in range(n_regions)
    ]
    dormitories = [
        StayDormitoryInput(region_idx=i % n_regions, name=f"Dormitory {i:02d}")
        for i in range(n_dorms)
    ]
    rooms = [
        StayRoomInput(
            dormitory_idx=i % n_dorms,
            number=f"R{i:03d}",
            floor=(i % 4) + 1,
        )
        for i in range(n_rooms)
    ]
    tiers = (LoyaltyTier.CALF, LoyaltyTier.SILVER, LoyaltyTier.GOLD, LoyaltyTier.MATRIARCH)
    guests = [
        StayGuestInput(
            first_name="Elephant",
            last_name=f"Guest {i:03d}",
            loyalty_tier_id=int(tiers[i % len(tiers)]),
        )
        for i in range(n_guests)
    ]
    bookings = [
        StayBookingInput(
            guest_idx=i % n_guests,
            reference_code=f"STAY-{i:05d}",
            status_id=int(BookingStatus.CONFIRMED)
            if (i % 2 == 0 or (rooms[i % n_rooms].dormitory_idx % n_regions) < 2)
            else int(BookingStatus.CHECKED_OUT),
            nights=(i % 7) + 1,
        )
        for i in range(n_bookings)
    ]
    assignments = [
        StayRoomAssignmentInput(
            booking_idx=i,
            room_idx=i % n_rooms,
            assigned_label=f"ASN-{i:04d}",
        )
        for i in range(n_bookings)
    ]
    charges = [
        StayChargeInput(
            booking_idx=b,
            description=f"Stay line {c} for {b}",
            amount=Decimal(f"{20 + c * 7}.50"),
        )
        for b in range(n_bookings)
        for c in range(charges_per_booking)
    ]
    methods = (PaymentMethod.CARD, PaymentMethod.TRANSFER, PaymentMethod.VOUCHER)
    payments = [
        StayPaymentInput(
            booking_idx=b,
            payment_method_id=int(methods[(b + p) % len(methods)]),
            amount=Decimal(f"{100 + (b % 50) * 5}.00"),
        )
        for b in range(n_bookings)
        for p in range(payments_per_booking)
    ]
    return StayGraphDataset(
        regions=regions,
        dormitories=dormitories,
        rooms=rooms,
        guests=guests,
        assignments=assignments,
        bookings=bookings,
        charges=charges,
        payments=payments,
    )


def expected_stay_graph_digest(
    dataset: StayGraphDataset, region_codes: tuple[str, ...] = TARGET_REGION_CODES
) -> list[StayDigestRow]:
    allowed = set(region_codes)
    charge_totals: dict[int, tuple[int, Decimal]] = {}
    for ch in dataset.charges:
        cnt, tot = charge_totals.get(ch.booking_idx, (0, Decimal("0.00")))
        charge_totals[ch.booking_idx] = (cnt + 1, tot + ch.amount)

    payment_totals: dict[int, tuple[int, Decimal]] = {}
    for pm in dataset.payments:
        cnt, tot = payment_totals.get(pm.booking_idx, (0, Decimal("0.00")))
        payment_totals[pm.booking_idx] = (cnt + 1, tot + pm.amount)

    assignment_by_booking = {a.booking_idx: a for a in dataset.assignments}

    rows: list[StayDigestRow] = []
    for idx, booking in enumerate(dataset.bookings):
        if booking.status_id != int(BookingStatus.CONFIRMED):
            continue
        asn = assignment_by_booking[idx]
        room = dataset.rooms[asn.room_idx]
        dorm = dataset.dormitories[room.dormitory_idx]
        region = dataset.regions[dorm.region_idx]
        if region.code not in allowed:
            continue
        guest = dataset.guests[booking.guest_idx]
        c_cnt, c_tot = charge_totals.get(idx, (0, Decimal("0.00")))
        p_cnt, p_tot = payment_totals.get(idx, (0, Decimal("0.00")))
        rows.append(
            (
                booking.reference_code,
                f"{guest.first_name} {guest.last_name}",
                room.number,
                dorm.name,
                region.code,
                c_cnt,
                c_tot.quantize(Decimal("0.01")),
                p_cnt,
                p_tot.quantize(Decimal("0.01")),
            )
        )
    rows.sort(key=lambda r: r[0])
    return rows


def verify_stay_graph(stays: Sequence[Any], expected: list[StayDigestRow]) -> None:
    actual: list[StayDigestRow] = []
    for stay in stays:
        room = stay.room_assignment.room
        dorm = room.dormitory
        region = dorm.region
        c_tot = sum((Decimal(c.amount) for c in stay.charges), Decimal("0.00"))
        p_tot = sum((Decimal(p.amount) for p in stay.payments), Decimal("0.00"))
        actual.append(
            (
                str(stay.reference_code),
                f"{stay.guest.first_name} {stay.guest.last_name}",
                str(room.number),
                str(dorm.name),
                str(region.code),
                len(stay.charges),
                c_tot.quantize(Decimal("0.01")),
                len(stay.payments),
                p_tot.quantize(Decimal("0.01")),
            )
        )
    actual.sort(key=lambda r: r[0])
    if actual != expected:
        raise AssertionError(
            f"deep_join_graph mismatch: got {len(actual)} stays (first={actual[:2]}), "
            f"expected {len(expected)} stays (first={expected[:2]})"
        )


def compute_checkin_billing(
    *,
    floor: int,
    room_number: str,
    loyalty_tier_id: int,
    prior_count: int,
    nights: int,
) -> tuple[tuple[tuple[str, Decimal], ...], Decimal, int]:
    """Pure Python billing calculation between Wave 1 reads and Wave 2 writes."""
    nightly = Decimal("80.00") + Decimal("15.00") * floor
    rate_mult = {
        int(LoyaltyTier.MATRIARCH): Decimal("0.80"),
        int(LoyaltyTier.GOLD): Decimal("0.90"),
        int(LoyaltyTier.SILVER): Decimal("0.95"),
    }.get(loyalty_tier_id, Decimal("1.00"))
    room_total = (nightly * nights * rate_mult).quantize(Decimal("0.01"))
    city_tax = (Decimal("3.50") * nights).quantize(Decimal("0.01"))
    service_fee = Decimal("7.50") if prior_count > 0 else Decimal("12.50")
    charges = (
        (f"nightly:{room_number}", room_total),
        ("city_tax", city_tax),
        ("service_fee", service_fee),
    )
    total = room_total + city_tax + service_fee
    new_tier = (
        int(LoyaltyTier.MATRIARCH)
        if prior_count >= 3
        else (int(LoyaltyTier.GOLD) if prior_count >= 1 else loyalty_tier_id)
    )
    return charges, total, new_tier


def compute_escalation_decision(
    *,
    region_code: str,
    floor: int,
    nights: int,
) -> tuple[Decimal, int]:
    """Pure Python policy decision after 5 strictly data-dependent lookup hops."""
    high_priority = region_code in TARGET_REGION_CODES or floor >= 3
    surcharge = (
        (Decimal("12.50") * nights).quantize(Decimal("0.01")) if high_priority else Decimal("15.00")
    )
    new_status = (
        int(BookingStatus.ESCALATED_PRIORITY)
        if high_priority
        else int(BookingStatus.ESCALATED_STANDARD)
    )
    return surcharge, new_status
