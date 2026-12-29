# Explicit Nested Select.into(), 1-RTT Select.include() anti-Cartesian loading, and pool.json().

import asyncio
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    CardPayment,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
)

SCHEMA = "ex_nested_hydration_and_graphs"


@dataclass(frozen=True, kw_only=True, slots=True)
class RegionCard:
    region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DormCard:
    dormitory_id: int
    code: str
    city: str
    region: RegionCard | None


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestCard:
    guest_id: int
    full_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class RoomCard:
    room_id: int
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ConciergeStayCard:
    booking_id: int
    reference_code: str
    guest: GuestCard
    dormitory: DormCard
    room: RoomCard | None


@dataclass(frozen=True, kw_only=True, slots=True)
class ChargeRef:
    charge_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class PaymentRef:
    payment_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class BookingWithFolio:
    booking_id: int
    reference_code: str
    charges: list[ChargeRef]
    payments: list[PaymentRef]


@dataclass(frozen=True, kw_only=True, slots=True)
class BookingRef:
    reference_code: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DormBookings:
    code: str
    bookings: list[BookingRef]


@dataclass(frozen=True, kw_only=True, slots=True)
class RegionPortfolio:
    code: str
    dormitories: list[DormBookings]


async def nested_into_multi_hop_board(pool: pgd.Pool) -> None:
    # Explicit multi-hop JOIN + LEFT JOIN hydrated into nested __slots__ dataclasses in 1 RTT.
    # Zero implicit auto-joins, zero global state, and NULL-safe SubDto | None handling.
    async with pool.trace() as tr:
        cards = await pool.all(
            pgd.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(Dormitory)
            .join(Region, kind=pgd.enums.JoinKind.LEFT)
            .join(RoomAssignment, kind=pgd.enums.JoinKind.LEFT)
            .join(Room, via=RoomAssignment.room_id, kind=pgd.enums.JoinKind.LEFT)
            .order_by(Booking.reference_code.asc())
            .into(ConciergeStayCard)
        )
    has_dict = any(hasattr(c, "__dict__") or hasattr(c.guest, "__dict__") for c in cards)
    summary = ", ".join(
        f"{c.reference_code}({c.guest.full_name.split()[0]}@{c.dormitory.code}/"
        f"rm={c.room.number if c.room else 'none'})"
        for c in cards
    )
    print(f"board ({tr.rtts} RTT, __dict__={has_dict}): {summary}")
    # => board (1 RTT, __dict__=False): FN-NH-001(Jumbo@LIS/rm=304), FN-NH-002(Pip@LIS/rm=none)


async def include_vs_cartesian_trap(pool: pgd.Pool) -> None:
    # 1. Naive multi-1:N JOIN multiplies M charges x N payments (3 x 2 = 6 rows for 1 booking!).
    naive_rows = await pool.all(
        pgd.select(Booking)
        .join(Charge)
        .join(Payment)
        .columns(Booking.reference_code, Charge.charge_id, Payment.payment_id)
        .where(Booking.reference_code == "FN-NH-001")
    )
    print(f"naive multi-1:N JOIN rows={len(naive_rows)} (3 charges x 2 payments Cartesian trap)")
    # => naive multi-1:N JOIN rows=6 (3 charges x 2 payments Cartesian trap)

    # 2. Select.include() decorrelates sibling 1:N children via CTE + columnar array_agg in 1 RTT.
    async with pool.trace() as tr:
        folios = await pool.all(
            pgd.select(Booking)
            .include(pgd.include(Charge, alias="charges", order_by=(Charge.charge_id.asc(),)))
            .include(pgd.include(Payment, alias="payments", order_by=(Payment.payment_id.asc(),)))
            .order_by(Booking.reference_code.asc())
            .into(BookingWithFolio)
        )
    counts = ", ".join(
        f"{b.reference_code}(c={len(b.charges)},p={len(b.payments)})" for b in folios
    )
    print(f"include ({tr.rtts} RTT, {tr.statement_count} stmt): {counts}")
    # => include (1 RTT, 1 stmt): FN-NH-001(c=3,p=2), FN-NH-002(c=1,p=0)

    # 3. Nest pgd.include() arbitrarily deep and serialize straight in PostgreSQL via pool.json().
    async with pool.trace() as tr_json:
        payload = await pool.json(
            pgd.select(Region)
            .include(
                pgd.include(Dormitory, alias="dormitories", order_by=Dormitory.code.asc()).include(
                    pgd.include(Booking, alias="bookings", order_by=Booking.reference_code.asc())
                )
            )
            .order_by(Region.code.asc())
            .into(RegionPortfolio)
        )
    tree = json.loads(payload)
    dorm_json = tree[0]["dormitories"][0]
    refs = [b["reference_code"] for b in dorm_json["bookings"]]
    print(f"pool.json ({tr_json.rtts} RTT): {tree[0]['code']} -> {dorm_json['code']} ({refs})")
    # => pool.json (1 RTT): IBE -> LIS (['FN-NH-001', 'FN-NH-002'])


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT2_TABLES)
    iberia = await pool.one(
        pgd.insert(Region).values(Region(code="IBE", name="Iberia")).returning(Region)
    )
    dorm, rooms, guests = await seed_lisbon_dorm(pool)
    await pool.execute(
        pgd.update(Dormitory)
        .set(region_id=iberia.region_id)
        .where(Dormitory.dormitory_id == dorm.dormitory_id)
    )
    jumbo, pip, _ = guests
    penthouse = next(r for r in rooms if r.number == "304")
    b1, b2 = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 11, 1), upper=date(2026, 11, 4)),
                    reference_code="FN-NH-001",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=pip.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 11, 2), upper=date(2026, 11, 3)),
                    reference_code="FN-NH-002",
                ),
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pgd.insert(RoomAssignment).values(
            RoomAssignment(room_id=penthouse.room_id, stay=b1.stay, booking_id=b1.booking_id)
        )
    )
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b1.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Penthouse (3 nights)",
                    quantity=3,
                    unit_price=Decimal("180.00"),
                ),
                Charge(
                    booking_id=b1.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Mud spa",
                    quantity=1,
                    unit_price=Decimal("45.00"),
                ),
                Charge(
                    booking_id=b1.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanuts",
                    quantity=2,
                    unit_price=Decimal("15.00"),
                ),
                Charge(
                    booking_id=b2.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Pod (1 night)",
                    quantity=1,
                    unit_price=Decimal("90.00"),
                ),
            ],
        )
    )
    await pool.execute(
        pgd.insert_many(
            CardPayment,
            [
                CardPayment(booking_id=b1.booking_id, amount=Decimal("300.00"), card_last4="4242"),
                CardPayment(booking_id=b1.booking_id, amount=Decimal("315.00"), card_last4="4242"),
            ],
        )
    )


async def run(pool: pgd.Pool) -> None:
    await nested_into_multi_hop_board(pool)
    await include_vs_cartesian_trap(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
