from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import NamedTuple

from pydantic import BaseModel

import pgdorm as pg
from pgdorm.testing import TestDB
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
    RoomCategory,
    Species,
    SpeciesType,
    TaskKind,
)


async def test_select_include_1n_mn_sti_cti_typetable_dtos_and_limit_in_1_rtt(
    dorm_db: TestDB,
) -> None:
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="INC", name="Includeia")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="IN1",
                name="Include House",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 3, 1),
            )
        )
        .returning(Dormitory)
    )
    r1 = await dorm_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
                max_weight_kg=5000,
            )
        )
        .returning(Room)
    )
    await dorm_db.one(
        pg.insert(CleaningTask)
        .values(
            CleaningTask(
                room_id=r1.room_id,
                summary="Sweep straw",
                claimed_by="Lina",
                extra_towels=4,
                peanut_refill_kg=2,
            )
        )
        .returning(CleaningTask)
    )
    lead = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="lead@inc.pt", first_name="Jumbo", last_name="Alpha"))
        .returning(Guest)
    )
    c1 = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="c1@inc.pt", first_name="Pip", last_name="Beta"))
        .returning(Guest)
    )
    c2 = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="c2@inc.pt", first_name="Babar", last_name="Gamma"))
        .returning(Guest)
    )
    b1 = await dorm_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=lead.guest_id,
                stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                reference_code="INC-01",
            )
        )
        .returning(Booking)
    )
    await dorm_db.execute(
        pg.insert(Booking).values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=lead.guest_id,
                stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 2)),
                reference_code="INC-02",
            )
        )
    )
    await dorm_db.execute(
        pg.insert_many(
            BookingGuest,
            [
                BookingGuest(booking_id=b1.booking_id, guest_id=c1.guest_id),
                BookingGuest(booking_id=b1.booking_id, guest_id=c2.guest_id),
            ],
        )
    )
    await dorm_db.execute(
        pg.insert(BankTransfer).values(
            BankTransfer(
                booking_id=b1.booking_id,
                amount=Decimal("420.50"),
                iban="PT50000201231234567890154",
            )
        )
    )
    await dorm_db.execute(
        pg.insert(CardPayment).values(
            CardPayment(booking_id=b1.booking_id, amount=Decimal("99.00"), card_last4="4242")
        )
    )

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
        pg.select(Booking)
        .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
        .include(Payment, alias="top_payment", order_by=Payment.amount.desc(), limit=1)
        .include(Payment, alias="pay_kw", order_by=Payment.payment_id.asc())
        .include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc())
        .include(Guest, through=BookingGuest, alias="comp_dc", order_by=Guest.first_name.asc())
        .include(Guest, through=BookingGuest, alias="comp_nt", order_by=Guest.first_name.asc())
        .include(
            SpeciesType,
            alias="species_list",
            on=SpeciesType.pk == SpeciesType.SAVANNA,
            order_by=SpeciesType.pk.asc(),
        )
        .order_by(Booking.reference_code.asc())
        .into(_BookingGraph)
    )

    async with dorm_db.trace() as tr:
        rows = await dorm_db.all(q_graph)
    assert tr.rtts == 1
    assert len(rows) == 2

    first, second = rows
    assert first.booking.reference_code == "INC-01"
    assert len(first.payments) == 2
    assert isinstance(first.payments[0], BankTransfer)
    assert isinstance(first.payments[1], CardPayment)
    assert first.payments[0].amount == Decimal("420.50")
    assert first.payments[1].amount == Decimal("99.00")
    assert len(first.top_payment) == 1
    assert first.top_payment[0].amount == Decimal("420.50")
    assert [p.amount for p in first.pay_kw] == [Decimal("420.50"), Decimal("99.00")]
    assert isinstance(first.companions, tuple)
    assert [g.first_name for g in first.companions] == ["Babar", "Pip"]
    assert [g.first_name for g in first.comp_dc] == ["Babar", "Pip"]
    assert [g.email for g in first.comp_nt] == ["c2@inc.pt", "c1@inc.pt"]
    assert first.species_list == [Species.SAVANNA]

    # 0-child parent gets empty lists / tuples
    assert second.booking.reference_code == "INC-02"
    assert second.payments == []
    assert second.top_payment == ()
    assert second.companions == ()
    assert second.comp_dc == []
    assert second.comp_nt == ()

    # 2. CTI subtype collection (`Room` -> `list[CleaningTask]`) + `Range[date]` on `list[Booking]`
    class _RoomWithTasks(BaseModel):
        room_id: int
        tasks: list[CleaningTask]

    room_rows = await dorm_db.all(
        pg.select(Room)
        .include(CleaningTask, alias="tasks", order_by=CleaningTask.task_id.asc())
        .where(Room.room_id == r1.room_id)
        .into(_RoomWithTasks)
    )
    assert len(room_rows) == 1
    assert len(room_rows[0].tasks) == 1
    ct = room_rows[0].tasks[0]
    assert isinstance(ct, CleaningTask)
    assert ct.task_kind_type_id == TaskKind.CLEANING
    assert ct.summary == "Sweep straw"
    assert ct.extra_towels == 4

    class _DormWithBookings(BaseModel):
        dormitory_id: int
        bookings: list[Booking]

    dorm_rows = await dorm_db.all(
        pg.select(Dormitory)
        .include(Booking, alias="bookings", order_by=Booking.reference_code.asc())
        .where(Dormitory.dormitory_id == dorm.dormitory_id)
        .into(_DormWithBookings)
    )
    assert len(dorm_rows[0].bookings) == 2
    assert dorm_rows[0].bookings[0].stay == pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4))

    # 3. Exercise scalar/temporal/array/float/Decimal/UUID/range JSONB coercions via .include()
    await dorm_db.execute(
        pg.insert(DoorEvent).values(
            DoorEvent(
                scanned_at=datetime(2026, 7, 2, 12, 30, tzinfo=UTC),
                dormitory_id=dorm.dormitory_id,
                room_id=r1.room_id,
                badge_code="INC-SCAN-1",
                species_type_id=Species.SAVANNA,
                granted=True,
                weight_kg=4250.5,
                tariff_eur=Decimal("88.50"),
            )
        )
    )
    await dorm_db.insert(
        Booking(
            dormitory_id=dorm.dormitory_id,
            primary_guest_id=lead.guest_id,
            stay=pg.Range(empty=True),
            reference_code="INC-EMPTY-RANGE",
        )
    )
    await dorm_db.insert(
        Booking(
            dormitory_id=dorm.dormitory_id,
            primary_guest_id=lead.guest_id,
            stay=pg.Range(lower=date(2026, 8, 1), upper=None),
            reference_code="INC-OPEN-RANGE",
        )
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
        pg.select(Region)
        .include(Dormitory, alias="dorms", order_by=Dormitory.code.asc())
        .where(Region.region_id == reg.region_id)
        .into(_RegionWithDorms)
    )
    assert len(reg_rows) == 1
    assert reg_rows[0].dorms[0].check_in == dorm.check_in
    assert reg_rows[0].dorms[0].opened_on == dorm.opened_on
    assert reg_rows[0].dorms[0].city_tax == dorm.city_tax

    full_dorm = await dorm_db.one(
        pg.select(Dormitory)
        .include(Room, alias="rooms", order_by=Room.number.asc())
        .include(DoorEvent, alias="events", order_by=DoorEvent.scanned_at.asc())
        .include(Booking, alias="bookings", order_by=Booking.reference_code.asc())
        .where(Dormitory.dormitory_id == dorm.dormitory_id)
        .into(_DormFullGraph)
    )
    assert full_dorm.rooms[0].amenities == []
    assert full_dorm.events[0].weight_kg == 4250.5
    assert full_dorm.events[0].tariff_eur == Decimal("88.50")
    by_ref = {b.reference_code: b for b in full_dorm.bookings}
    assert by_ref["INC-EMPTY-RANGE"].stay.empty is True
    assert by_ref["INC-OPEN-RANGE"].stay.lower == date(2026, 8, 1)
    assert by_ref["INC-OPEN-RANGE"].stay.upper is None
