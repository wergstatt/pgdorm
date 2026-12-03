"""Workload 11: 7-table Elephant Dormitory Stay Graph dataset and verifier."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

TARGET_REGION_CODES: tuple[str, ...] = ("REG-00", "REG-01")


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
    room_number: str
    floor: int


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGuestInput:
    name: str
    tier: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRoomAssignmentInput:
    room_idx: int
    assigned_label: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayBookingInput:
    guest_idx: int
    assignment_idx: int
    reference_code: str
    status: str
    nights: int


@dataclass(frozen=True, kw_only=True, slots=True)
class StayChargeInput:
    booking_idx: int
    description: str
    amount_eur: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPaymentInput:
    booking_idx: int
    method: str
    paid_eur: Decimal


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
            room_number=f"R{i:03d}",
            floor=(i % 4) + 1,
        )
        for i in range(n_rooms)
    ]
    tiers = ("bronze", "silver", "gold", "platinum")
    guests = [
        StayGuestInput(name=f"Elephant Guest {i:03d}", tier=tiers[i % len(tiers)])
        for i in range(n_guests)
    ]
    assignments = [
        StayRoomAssignmentInput(room_idx=i % n_rooms, assigned_label=f"ASN-{i:04d}")
        for i in range(n_bookings)
    ]
    bookings = [
        StayBookingInput(
            guest_idx=i % n_guests,
            assignment_idx=i,
            reference_code=f"STAY-{i:05d}",
            status="active"
            if (i % 2 == 0 or (rooms[i % n_rooms].dormitory_idx % n_regions) < 2)
            else "closed",
            nights=(i % 7) + 1,
        )
        for i in range(n_bookings)
    ]
    charges = [
        StayChargeInput(
            booking_idx=b,
            description=f"Stay line {c} for {b}",
            amount_eur=Decimal(f"{20 + c * 7}.50"),
        )
        for b in range(n_bookings)
        for c in range(charges_per_booking)
    ]
    methods = ("card", "wire", "peanuts")
    payments = [
        StayPaymentInput(
            booking_idx=b,
            method=methods[(b + p) % len(methods)],
            paid_eur=Decimal(f"{100 + (b % 50) * 5}.00"),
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
        charge_totals[ch.booking_idx] = (cnt + 1, tot + ch.amount_eur)

    payment_totals: dict[int, tuple[int, Decimal]] = {}
    for pm in dataset.payments:
        cnt, tot = payment_totals.get(pm.booking_idx, (0, Decimal("0.00")))
        payment_totals[pm.booking_idx] = (cnt + 1, tot + pm.paid_eur)

    rows: list[StayDigestRow] = []
    for idx, booking in enumerate(dataset.bookings):
        if booking.status != "active":
            continue
        asn = dataset.assignments[booking.assignment_idx]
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
                guest.name,
                room.room_number,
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
        c_tot = sum((Decimal(c.amount_eur) for c in stay.charges), Decimal("0.00"))
        p_tot = sum((Decimal(p.paid_eur) for p in stay.payments), Decimal("0.00"))
        actual.append(
            (
                str(stay.reference_code),
                str(stay.guest.name),
                str(room.room_number),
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
    tier: str,
    prior_count: int,
    nights: int,
) -> tuple[tuple[tuple[str, Decimal], ...], Decimal, str]:
    """Pure Python billing calculation between Wave 1 reads and Wave 2 writes."""
    nightly = Decimal("80.00") + Decimal("15.00") * floor
    rate_mult = {
        "platinum": Decimal("0.80"),
        "gold": Decimal("0.90"),
        "silver": Decimal("0.95"),
    }.get(tier, Decimal("1.00"))
    room_total = (nightly * nights * rate_mult).quantize(Decimal("0.01"))
    city_tax = (Decimal("3.50") * nights).quantize(Decimal("0.01"))
    service_fee = Decimal("7.50") if prior_count > 0 else Decimal("12.50")
    charges = (
        (f"nightly:{room_number}", room_total),
        ("city_tax", city_tax),
        ("service_fee", service_fee),
    )
    total = room_total + city_tax + service_fee
    new_tier = "platinum" if prior_count >= 3 else ("gold" if prior_count >= 1 else tier)
    return charges, total, new_tier


def compute_escalation_decision(
    *,
    region_code: str,
    floor: int,
    nights: int,
) -> tuple[Decimal, str]:
    """Pure Python policy decision after 5 strictly data-dependent lookup hops."""
    high_priority = region_code in TARGET_REGION_CODES or floor >= 3
    surcharge = (
        (Decimal("12.50") * nights).quantize(Decimal("0.01")) if high_priority else Decimal("15.00")
    )
    new_status = "escalated_priority" if high_priority else "escalated_standard"
    return surcharge, new_status
