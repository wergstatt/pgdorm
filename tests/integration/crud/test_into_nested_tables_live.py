from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import pytest
from pydantic import BaseModel, computed_field

import pgdorm as pg
from pgdorm.migrate import AlterColumnType, apply_ddl
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingChannelType,
    BookingGuest,
    BookingStatusType,
    CardPayment,
    CleaningTask,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
    Task,
    TaskKindType,
)


async def test_nested_table_projections_live(dorm_db: TestDB) -> None:
    iberia = await dorm_db.one(
        pg.insert(Region).values(Region(code="IBR", name="Iberia")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=iberia.region_id,
                code="LIS-N",
                name="Lisbon Nest",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    room_busy = await dorm_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="301",
                floor=3,
                room_category_type_id=RoomCategory.PENTHOUSE,
                max_guests=2,
                max_weight_kg=6000,
            )
        )
        .returning(Room)
    )
    room_idle = await dorm_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="302",
                floor=3,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
                max_weight_kg=5000,
            )
        )
        .returning(Room)
    )
    await dorm_db.execute(
        pg.insert(CleaningTask).values(
            CleaningTask(
                room_id=room_busy.room_id,
                summary="Deep trunk wash",
                extra_towels=4,
            )
        )
    )
    jumbo = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="jumbo@nest.pt", first_name="Jumbo", last_name="Tagus"))
        .returning(Guest)
    )
    pip = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="pip@nest.pt", first_name="Pip", last_name="Sintra"))
        .returning(Guest)
    )
    b1, b2, _b3 = await dorm_db.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="NEST-01",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 3)),
                    reference_code="NEST-02",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=pip.guest_id,
                    stay=pg.Range(lower=date(2026, 9, 1), upper=date(2026, 9, 2)),
                    reference_code="NEST-03",
                ),
            ],
        ).returning(Booking)
    )
    await dorm_db.execute(
        pg.insert(BookingGuest).values(
            BookingGuest(booking_id=b1.booking_id, guest_id=pip.guest_id)
        )
    )
    await dorm_db.execute(
        pg.insert(RoomAssignment).values(
            RoomAssignment(
                booking_id=b1.booking_id,
                room_id=room_busy.room_id,
                stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
            )
        )
    )
    await dorm_db.execute(
        pg.insert(BankTransfer).values(
            BankTransfer(
                booking_id=b1.booking_id,
                amount=Decimal("320.00"),
                iban="PT50000201231234567890154",
            )
        )
    )
    await dorm_db.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=b2.booking_id,
                amount=Decimal("180.00"),
                card_last4="4242",
            )
        )
    )

    Lead = Guest.alias("lead")
    Companion = Guest.alias("companion")

    class _BookingFull(BaseModel):
        booking: Booking
        dormitory: Dormitory
        lead: Guest
        companion: Guest | None
        room: Room | None
        payment: Payment | None
        status: BookingStatusType

        @computed_field
        @property
        def nights(self) -> int:
            assert self.booking.stay.lower is not None
            assert self.booking.stay.upper is not None
            return (self.booking.stay.upper - self.booking.stay.lower).days

    base_q = (
        pg.select(Booking)
        .join(Dormitory)
        .join(BookingStatusType)
        .join(Lead, via=Booking.primary_guest_id)
        .left_join(BookingGuest, via=BookingGuest.booking_id)
        .left_join(Companion, via=BookingGuest.guest_id)
        .left_join(RoomAssignment)
        .left_join(Room, via=RoomAssignment.room_id)
        .left_join(Payment, via=Payment.booking_id)
        .order_by(Booking.reference_code.asc())
    )
    async with dorm_db.trace() as tr:
        full_rows = await dorm_db.all(base_q.into(_BookingFull))
    assert tr.rtts == 1
    assert len(full_rows) == 3

    r1, r2, r3 = full_rows
    assert isinstance(r1.booking, Booking)
    assert r1.booking.reference_code == "NEST-01"
    assert isinstance(r1.dormitory, Dormitory)
    assert r1.dormitory.code == "LIS-N"
    assert isinstance(r1.lead, Guest)
    assert r1.lead.first_name == "Jumbo"
    assert isinstance(r1.companion, Guest)
    assert r1.companion.first_name == "Pip"
    assert isinstance(r1.room, Room)
    assert r1.room.number == "301"
    assert isinstance(r1.payment, BankTransfer)
    assert r1.payment.iban == "PT50000201231234567890154"
    assert r1.status is BookingStatusType.CONFIRMED
    assert r1.nights == 3
    dumped_r1 = r1.model_dump_json()
    assert "PT50000201231234567890154" not in dumped_r1
    assert '"iban":"<redacted>"' in dumped_r1

    assert r2.companion is None
    assert r2.room is None
    assert isinstance(r2.payment, CardPayment)
    assert r2.payment.card_last4 == "4242"
    assert r3.companion is None
    assert r3.room is None
    assert r3.payment is None

    # 3-level nesting: BaseModel -> kw_only dataclass -> NamedTuple -> Guest | None,
    # plus nullable grouping container collapsing to None and NamedTuple outer container.
    class _CompanionSlot(NamedTuple):
        companion: Guest | None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _PartyBox:
        lead: Guest
        extra: _CompanionSlot

    class _DeepOuterBM(BaseModel):
        booking: Booking
        party: _PartyBox
        room_slot: _CompanionSlot | None

    class _RoomBoxNT(NamedTuple):
        room: Room | None

    class _OuterNT(NamedTuple):
        booking: Booking
        party: _PartyBox
        assigned: _RoomBoxNT | None

    deep_bm = await dorm_db.all(base_q.into(_DeepOuterBM))
    assert deep_bm[0].party.lead.first_name == "Jumbo"
    assert deep_bm[0].party.extra.companion is not None
    assert deep_bm[0].party.extra.companion.first_name == "Pip"
    assert deep_bm[1].party.extra.companion is None
    assert deep_bm[1].room_slot is None

    deep_nt = await dorm_db.all(base_q.into(_OuterNT))
    assert deep_nt[0].assigned is not None
    assert deep_nt[0].assigned.room is not None
    assert deep_nt[0].assigned.room.number == "301"
    assert deep_nt[1].assigned is None

    # CTI joined subtype (CleaningTask) + optional TypeTable via LEFT JOIN chain.
    CT = CleaningTask.alias("ct")

    class _RoomOpsView(BaseModel):
        room: Room
        cleaning: CleaningTask | None
        booking: Booking | None
        status: BookingStatusType | None

    room_rows = await dorm_db.all(
        pg.select(Room)
        .left_join(CT)
        .left_join(RoomAssignment)
        .left_join(Booking, via=RoomAssignment.booking_id)
        .left_join(BookingStatusType, via=Booking.booking_status_type_id)
        .order_by(Room.room_id.asc())
        .into(_RoomOpsView)
    )
    assert len(room_rows) == 2
    assert room_rows[0].room.room_id == room_busy.room_id
    assert isinstance(room_rows[0].cleaning, CleaningTask)
    assert room_rows[0].cleaning.summary == "Deep trunk wash"
    assert room_rows[0].cleaning.extra_towels == 4
    assert room_rows[0].status is BookingStatusType.CONFIRMED
    assert room_rows[1].room.room_id == room_idle.room_id
    assert room_rows[1].cleaning is None
    assert room_rows[1].booking is None
    assert room_rows[1].status is None


async def test_nested_table_oid_drift_and_null_guard_live(pg_db: TestDB) -> None:
    await pg_db.create_all(
        SpeciesType,
        RoomCategoryType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        PaymentMethodType,
        TaskKindType,
        Region,
        Dormitory,
        Room,
        Guest,
        Booking,
        RoomAssignment,
        Task,
    )
    reg = await pg_db.one(
        pg.insert(Region).values(Region(code="DRF", name="Drift")).returning(Region)
    )
    dorm = await pg_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="DRF-1",
                name="Drift Dorm",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(Guest(email="drift@dorm.pt", first_name="Drift", last_name="Test"))
        .returning(Guest)
    )
    await pg_db.execute(
        pg.insert(Booking).values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 3)),
                reference_code="DRF-B1",
            )
        )
    )
    room = await pg_db.one(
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

    # 1. Runtime Rust non-optional all-NULL guards for Table and TypeTable slices.
    class _RoomWithOptBooking(BaseModel):
        room: Room
        booking: Booking | None
        status: BookingStatusType | None

    q_null = (
        pg.select(Room)
        .left_join(RoomAssignment)
        .left_join(Booking, via=RoomAssignment.booking_id)
        .left_join(BookingStatusType, via=Booking.booking_status_type_id)
        .into(_RoomWithOptBooking)
    )
    compiled_null = pg_db._compile(q_null)
    assert q_null._into is not None
    orig_plan = getattr(q_null._into, "__pg_nested_plan__", None)
    assert orig_plan is not None
    # Flip booking field's nullable flag to False to verify Rust's typed all-NULL guard.
    f_room, f_booking, f_status = orig_plan[5]
    strict_booking_plan = (
        *orig_plan[:5],
        (
            f_room,
            (f_booking[0], (f_booking[1][0], False, f_booking[1][2], f_booking[1][3])),
            f_status,
        ),
    )
    strict_booking_carrier = type(
        "_StrictBookingCarrier", (), {"__pg_nested_plan__": strict_booking_plan}
    )
    with pytest.raises(ValueError, match="Non-optional nested table field Booking"):
        await pg_db._rust.execute_compiled(compiled_null, hydrate_cls=strict_booking_carrier)

    strict_status_plan = (
        *orig_plan[:5],
        (
            f_room,
            f_booking,
            (f_status[0], (f_status[1][0], False, f_status[1][2], f_status[1][3])),
        ),
    )
    strict_status_carrier = type(
        "_StrictStatusCarrier", (), {"__pg_nested_plan__": strict_status_plan}
    )
    with pytest.raises(ValueError, match="Non-optional nested TypeTable field BookingStatusType"):
        await pg_db._rust.execute_compiled(compiled_null, hydrate_cls=strict_status_carrier)

    # 2. TypeTable OID drift guard (wire text column where int4 TypeTable PK is expected).
    bad_tt_plan = (
        _RoomWithOptBooking,
        False,
        True,
        0,
        1,
        (("status", (BookingStatusType, False, 0, 1)),),
    )
    bad_tt_carrier = type("_BadTtCarrier", (), {"__pg_nested_plan__": bad_tt_plan})
    compiled_text = pg_db._compile(pg.select(Room).columns(Room.number))
    with pytest.raises(ValueError, match="Schema drift hydrating TypeTable BookingStatusType"):
        await pg_db._rust.execute_compiled(compiled_text, hydrate_cls=bad_tt_carrier)

    # 3. Nested Table OID drift guard after out-of-band ALTER COLUMN TYPE.
    class _BookingDorm(BaseModel):
        booking: Booking
        dormitory: Dormitory

    await apply_ddl(
        pg_db,
        AlterColumnType(table="dormitory", column="city_tax", new_type="text"),
        schema="core",
    )
    with pytest.raises(ValueError, match='Schema drift hydrating column "city_tax"'):
        await pg_db.all(pg.select(Booking).join(Dormitory).into(_BookingDorm))
    assert room.number == "101"
