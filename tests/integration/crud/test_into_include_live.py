from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import NamedTuple

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.testing import TestDB, anything, assert_matches, create, instance_of, make_factory
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingGuest,
    CardPayment,
    CleaningTask,
    DoorEvent,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    Species,
    SpeciesType,
    TaskKind,
)


async def test_select_include_1n_mn_sti_cti_typetable_dtos_and_limit_in_1_rtt(
    dorm_db: TestDB,
) -> None:
    reg = await create(dorm_db, Region)
    dorm = await create(dorm_db, Dormitory, region=reg, code="IN1", opened_on=date(2025, 3, 1))
    r1 = await create(dorm_db, Room, dormitory=dorm, number="101")
    await create(
        dorm_db,
        CleaningTask,
        room=r1,
        summary="Sweep straw",
        claimed_by="Lina",
        extra_towels=4,
        peanut_refill_kg=2,
    )
    lead, c1, c2 = await make_factory(Guest).create_many(
        dorm_db,
        [
            {"email": "lead@inc.pt", "first_name": "Jumbo"},
            {"email": "c1@inc.pt", "first_name": "Pip"},
            {"email": "c2@inc.pt", "first_name": "Babar"},
        ],
    )
    booking_f = make_factory(Booking)
    b1, _b2 = await booking_f.create_many(
        dorm_db,
        [
            {
                "stay": pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                "reference_code": "INC-01",
            },
            {"reference_code": "INC-02"},
        ],
        dormitory=dorm,
        primary_guest=lead,
    )
    await make_factory(BookingGuest).create_many(
        dorm_db, [{"guest": c1}, {"guest": c2}], booking=b1
    )
    await create(dorm_db, BankTransfer, booking=b1, amount=Decimal("420.50"))
    await create(dorm_db, CardPayment, booking=b1, amount=Decimal("99.00"))

    # 1. 1:N STI `list[Payment]` + M:N `tuple[Guest, ...]` + `TypeTable` + `limit=1` in 1 RTT
    class _PayBM(BaseModel):
        payment_id: int
        amount: Decimal

    @dataclass(frozen=True, slots=True)
    class _GuestPosDC:
        guest_id: int
        first_name: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _PayKwDC:
        payment_id: int
        amount: Decimal

    class _GuestMiniNT(NamedTuple):
        guest_id: int
        email: str

    class _BookingGraph(BaseModel):
        booking: Booking
        payments: list[Payment]
        top_payment: tuple[_PayBM, ...]
        pay_kw: list[_PayKwDC]
        companions: tuple[Guest, ...]
        comp_dc: list[_GuestPosDC]
        comp_nt: tuple[_GuestMiniNT, ...]
        species_list: list[SpeciesType]

    q_graph = (
        pgd.select(Booking)
        .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
        .include(pgd.include(Payment, alias="top_payment", order_by=Payment.amount.desc(), limit=1))
        .include(pgd.include(Payment, alias="pay_kw", order_by=Payment.payment_id.asc()))
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc()
            )
        )
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="comp_dc", order_by=Guest.first_name.asc()
            )
        )
        .include(
            pgd.include(
                Guest, through=BookingGuest, alias="comp_nt", order_by=Guest.first_name.asc()
            )
        )
        .include(
            pgd.include(
                SpeciesType,
                alias="species_list",
                on=SpeciesType.pk == SpeciesType.SAVANNA,
                order_by=SpeciesType.pk.asc(),
            )
        )
        .order_by(Booking.reference_code.asc())
        .into(_BookingGraph)
    )

    async with dorm_db.trace() as tr:
        rows = await dorm_db.all(q_graph)
    assert tr.rtts == 1
    assert_matches(
        rows,
        [
            {
                "booking": {"reference_code": "INC-01"},
                "payments": [
                    instance_of(BankTransfer, amount=Decimal("420.50")),
                    instance_of(CardPayment, amount=Decimal("99.00")),
                ],
                "top_payment": instance_of(tuple, [{"amount": Decimal("420.50")}]),
                "pay_kw": [{"amount": Decimal("420.50")}, {"amount": Decimal("99.00")}],
                "companions": instance_of(tuple, [{"first_name": "Babar"}, {"first_name": "Pip"}]),
                "comp_dc": [{"first_name": "Babar"}, {"first_name": "Pip"}],
                "comp_nt": instance_of(tuple, [{"email": "c2@inc.pt"}, {"email": "c1@inc.pt"}]),
                "species_list": instance_of(list, [Species.SAVANNA]),
            },
            # 0-child parent gets empty lists / tuples
            {
                "booking": {"reference_code": "INC-02"},
                "payments": instance_of(list, []),
                "top_payment": instance_of(tuple, ()),
                "companions": instance_of(tuple, ()),
                "comp_dc": instance_of(list, []),
                "comp_nt": instance_of(tuple, ()),
            },
        ],
    )

    # 2. CTI subtype collection (`Room` -> `list[CleaningTask]`) + `Range[date]` on `list[Booking]`
    class _RoomWithTasks(BaseModel):
        room_id: int
        tasks: list[CleaningTask]

    room_rows = await dorm_db.all(
        pgd.select(Room)
        .include(pgd.include(CleaningTask, alias="tasks", order_by=CleaningTask.task_id.asc()))
        .where(Room.room_id == r1.room_id)
        .into(_RoomWithTasks)
    )
    assert_matches(
        room_rows,
        [
            {
                "tasks": [
                    instance_of(
                        CleaningTask,
                        task_kind_type_id=TaskKind.CLEANING,
                        summary="Sweep straw",
                        extra_towels=4,
                    )
                ]
            }
        ],
    )

    class _DormWithBookings(BaseModel):
        dormitory_id: int
        bookings: list[Booking]

    dorm_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .include(pgd.include(Booking, alias="bookings", order_by=Booking.reference_code.asc()))
        .where(Dormitory.dormitory_id == dorm.dormitory_id)
        .into(_DormWithBookings)
    )
    assert_matches(
        dorm_rows[0].bookings,
        [{"stay": pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4))}, anything()],
    )

    # 3. Exercise scalar/temporal/array/float/Decimal/UUID/range JSONB coercions via .include()
    await create(
        dorm_db,
        DoorEvent,
        scanned_at=datetime(2026, 7, 2, 12, 30, tzinfo=UTC),
        dormitory=dorm,
        room=r1,
        badge_code="INC-SCAN-1",
        species_type_id=Species.SAVANNA,
        granted=True,
        weight_kg=4250.5,
        tariff_eur=Decimal("88.50"),
    )
    await booking_f.create_many(
        dorm_db,
        [
            {"stay": pgd.types.Range(empty=True), "reference_code": "INC-EMPTY-RANGE"},
            {
                "stay": pgd.types.Range(lower=date(2026, 8, 1), upper=None),
                "reference_code": "INC-OPEN-RANGE",
            },
        ],
        dormitory=dorm,
        primary_guest=lead,
    )

    class _RegionWithDorms(BaseModel):
        region_id: int
        dorms: list[Dormitory]

    class _DormFullGraph(BaseModel):
        dormitory_id: int
        rooms: list[Room]
        events: list[DoorEvent]
        bookings: list[Booking]

    reg_rows = await dorm_db.all(
        pgd.select(Region)
        .include(pgd.include(Dormitory, alias="dorms", order_by=Dormitory.code.asc()))
        .where(Region.region_id == reg.region_id)
        .into(_RegionWithDorms)
    )
    assert_matches(
        reg_rows,
        [
            {
                "dorms": [
                    {
                        "check_in": dorm.check_in,
                        "opened_on": dorm.opened_on,
                        "city_tax": dorm.city_tax,
                    }
                ]
            }
        ],
    )

    full_dorm = await dorm_db.one(
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .include(pgd.include(DoorEvent, alias="events", order_by=DoorEvent.scanned_at.asc()))
        .include(pgd.include(Booking, alias="bookings", order_by=Booking.reference_code.asc()))
        .where(Dormitory.dormitory_id == dorm.dormitory_id)
        .into(_DormFullGraph)
    )
    assert_matches(
        full_dorm,
        rooms=[{"amenities": instance_of(list, [])}],
        events=[{"weight_kg": 4250.5, "tariff_eur": Decimal("88.50")}],
    )
    by_ref = {b.reference_code: b for b in full_dorm.bookings}
    assert_matches(by_ref["INC-EMPTY-RANGE"].stay, empty=True)
    assert_matches(by_ref["INC-OPEN-RANGE"].stay, lower=date(2026, 8, 1), upper=None)
