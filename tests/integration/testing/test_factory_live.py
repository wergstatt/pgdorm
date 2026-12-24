"""Live PostgreSQL 19 integration tests for `pgdorm.testing.make_factory()`."""

from datetime import date
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB, assert_matches, build, create, make_factory
from tests.test_support.dorm import (
    BankTransfer,
    Bath,
    Booking,
    BookingGuest,
    CardPayment,
    Charge,
    ChargeKind,
    CleaningTask,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    KeycardIssue,
    MaintenanceTask,
    MudBath,
    Payment,
    PaymentMethod,
    Rate,
    RatePlan,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomFixture,
    SecurityAlert,
    StayQuote,
    Task,
    TaskKind,
)
from tests.test_support.model_fixtures import PaymentNote, ScalarTypeFixture

pytestmark = pytest.mark.integration


async def test_live_dormitory_fk_chains_diamond_sharing_and_typetables(dorm_db: TestDB) -> None:
    # Diamond graph: RoomAssignment -> Room -> Dormitory & Booking -> Dormitory shares 1 Dormitory.
    ra_f = make_factory(RoomAssignment)
    ra = await ra_f(dorm_db)

    dorms = await dorm_db.all(pgd.select(Dormitory))
    rooms = await dorm_db.all(pgd.select(Room))
    bookings = await dorm_db.all(pgd.select(Booking))
    guests = await dorm_db.all(pgd.select(Guest))
    assert len(dorms) == 1
    assert len(rooms) == 1
    assert len(bookings) == 1
    assert len(guests) == 1
    assert_matches(
        ra,
        room_id=rooms[0].room_id,
        booking_id=bookings[0].booking_id,
    )
    assert rooms[0].dormitory_id == dorms[0].dormitory_id
    assert bookings[0].dormitory_id == dorms[0].dormitory_id

    # Second call auto-increments ancestor unique counters without UniqueViolationError.
    ra2 = await ra_f(dorm_db)
    assert ra2.room_assignment_id != ra.room_assignment_id
    assert len(await dorm_db.all(pgd.select(Dormitory))) == 2

    # 4-level 1:1 chain: MudBath -> Bath -> RoomFixture -> Room -> Dormitory.
    mud = await make_factory(MudBath)(dorm_db, use=dorms[0])
    assert mud.mud_bath_id is not None
    assert len(await dorm_db.all(pgd.select(Dormitory))) == 2

    # DoorEvent diamond (Room + Dormitory) routes into default partition cleanly.
    ev = await make_factory(DoorEvent)(dorm_db, use=rooms[0], dormitory=dorms[0])
    assert_matches(ev, dormitory_id=dorms[0].dormitory_id, room_id=rooms[0].room_id)

    # Partitioned KeycardIssue & SecurityAlert, Charge (generated amount), Rate (TemporalUnique).
    kc = await make_factory(KeycardIssue)(dorm_db, use=guests[0])
    assert kc.guest_id == guests[0].guest_id
    alert = await make_factory(SecurityAlert)(dorm_db, use=dorms[0])
    assert alert.dormitory_id == dorms[0].dormitory_id
    charge = await make_factory(Charge)(
        dorm_db, use=bookings[0], quantity=3, unit_price=Decimal("40.00")
    )
    assert_matches(
        charge,
        booking_id=bookings[0].booking_id,
        charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
        amount=Decimal("120.00"),
    )
    rate = await make_factory(Rate)(dorm_db, use=dorms[0])
    assert rate.room_category_type_id is RoomCategory.BUNK


async def test_live_sti_variants_composite_fk_self_fk_and_nested_overrides(
    dorm_db: TestDB,
) -> None:
    # Self-FK nested override chain: Europe -> Portugal -> Lisbon Dormitory.
    dorm = await make_factory(Dormitory)(
        dorm_db,
        code="LIS",
        country="PT",
        region={
            "code": "PT",
            "name": "Portugal",
            "parent_region": {"code": "EU", "name": "Europe"},
        },
    )
    regions = await dorm_db.all(pgd.select(Region).order_by(Region.region_id.asc()))
    assert [r.code for r in regions] == ["EU", "PT"]
    assert regions[1].parent_region_id == regions[0].region_id
    assert dorm.region_id == regions[1].region_id

    # STI Payment & Task variants hydrate through concrete and root queries.
    card = await make_factory(CardPayment)(dorm_db, use=dorm, amount=Decimal("95.00"))
    bank = await make_factory(BankTransfer)(dorm_db, booking_id=card.booking_id)
    assert card.payment_method_type_id is PaymentMethod.CARD
    assert bank.payment_method_type_id is PaymentMethod.TRANSFER
    payments = await dorm_db.all(pgd.select(Payment).order_by(Payment.payment_id.asc()))
    assert [type(p) for p in payments] == [CardPayment, BankTransfer]

    clean = await make_factory(CleaningTask)(dorm_db, use=dorm, summary="Sweep straw")
    maint = await make_factory(MaintenanceTask)(dorm_db, room_id=clean.room_id)
    tasks = await dorm_db.all(pgd.select(Task).order_by(Task.task_id.asc()))
    assert [type(t) for t in tasks] == [CleaningTask, MaintenanceTask]
    assert clean.task_kind_type_id is TaskKind.CLEANING
    assert maint.task_kind_type_id is TaskKind.MAINTENANCE

    # Composite FK on StayQuote(dormitory_id, rate_plan_id) -> RatePlan(dormitory_id, rate_plan_id).
    quote = await make_factory(StayQuote)(
        dorm_db, dormitory=dorm, rate_plan={"name": "Summer 2026"}, nightly_price=Decimal("210.00")
    )
    plan = await dorm_db.one(pgd.select(RatePlan))
    assert_matches(
        quote,
        dormitory_id=dorm.dormitory_id,
        rate_plan_id=plan.rate_plan_id,
        nightly_price=Decimal("210.00"),
    )

    # Works directly inside an existing Transaction without opening a nested transaction.
    async with dorm_db.transaction() as tx:
        note = await make_factory(FrontDeskNote)(tx, use=dorm, message="VIP arrival")
        review = await make_factory(GuestReview)(tx, score=Decimal("4.9"))
    assert note.dormitory_id == dorm.dormitory_id
    assert review.score == Decimal("4.9")


async def test_live_create_many_unique_counters_and_custom_factories(dorm_db: TestDB) -> None:
    dorm_f = make_factory(Dormitory, defaults={"country": "PT", "opened_on": date(2025, 1, 1)})
    room_f = make_factory(
        Room, defaults=lambda n: {"number": f"10{n}", "floor": 1}, factories={Dormitory: dorm_f}
    )

    rooms = await room_f.create_many(dorm_db, 10, dormitory={"code": "OPO"})
    assert len(rooms) == 10
    assert [r.number for r in rooms[:3]] == ["101", "102", "103"]
    dorms = await dorm_db.all(pgd.select(Dormitory))
    assert len(dorms) == 1
    assert dorms[0].code == "OPO"
    assert dorms[0].country == "PT"

    # RoomAssignment TemporalUnique(room_id, stay): 5 rows on the SAME room never overlap!
    ras = await make_factory(RoomAssignment).create_many(dorm_db, 5, room=rooms[0], use=dorms[0])
    assert len(ras) == 5
    assert {ra.room_id for ra in ras} == {rooms[0].room_id}
    assert len({ra.stay for ra in ras}) == 5

    # 1:1 unique FK (Bath -> RoomFixture): 3 Baths create 3 RoomFixtures sharing 1 Room.
    baths = await make_factory(Bath).create_many(dorm_db, 3, use=rooms[0])
    assert len(baths) == 3
    assert len(await dorm_db.all(pgd.select(RoomFixture))) == 3

    # All-FK Unique(booking_id, guest_id) on BookingGuest: 3 distinct Guests attached to 1 Booking.
    booking = await dorm_db.one(pgd.select(Booking))
    bgs = await make_factory(BookingGuest).create_many(dorm_db, 3, booking=booking)
    assert len(bgs) == 3
    assert len({bg.guest_id for bg in bgs}) == 3

    # Synchronous build_many() + insert_many() ergonomics, plus one-shot create() / build().
    guest_f = make_factory(Guest, defaults=lambda n: {"first_name": f"Herd{n}"})
    built = guest_f.build_many([{"country": "BW"}, {"country": "KE"}, {"country": "PT"}])
    persisted = await dorm_db.insert_many(built)
    assert [g.first_name for g in persisted] == ["Herd1", "Herd2", "Herd3"]
    assert all(g.email.endswith("@example.test") for g in persisted)
    assert all(g.guest_id is not None and g.public_id is not None for g in persisted)

    # Heterogeneous per-row overrides in create_many() sharing one parent in 1 transaction.
    notes = await make_factory(FrontDeskNote).create_many(
        dorm_db,
        [{"message": "Morning shift"}, {"message": "Evening shift"}],
        use=dorms[0],
    )
    assert_matches(
        notes,
        [
            {"dormitory_id": dorms[0].dormitory_id, "message": "Morning shift"},
            {"dormitory_id": dorms[0].dormitory_id, "message": "Evening shift"},
        ],
    )

    # 1-RTT parentless fast path on live PG 19 (both parentless table and pre-supplied parent).
    async with dorm_db.trace() as tr_reg:
        eu = await create(dorm_db, Region, code="EU", name="Europe")
    assert tr_reg.rtts == 1
    assert eu.code == "EU"

    async with dorm_db.trace() as tr_room:
        r_fast = await create(dorm_db, Room, use=dorms[0], number="999")
    assert tr_room.rtts == 1
    assert r_fast.dormitory_id == dorms[0].dormitory_id

    unsaved = build(Guest, first_name="Koko")
    assert unsaved.first_name == "Koko"
    assert unsaved.email.endswith("@example.test")


async def test_live_full_scalar_matrix_and_sti_root_fk(pg_db: TestDB) -> None:
    await pg_db.create_all(ScalarTypeFixture)
    # Verify ScalarTypeFixture factory reset + create_many on real PG 19.
    sf = make_factory(ScalarTypeFixture)
    sf.reset()
    rows = await sf.create_many(pg_db, 3)
    assert len(rows) == 3
    assert [r.uniq_num for r in rows] == [1, 2, 3]
    assert all(r.opt_note is None for r in rows)

    # Also verify FK targeting STI root (PaymentNote -> Payment) against real PostgreSQL.
    from tests.test_support.dorm import ACT2_TABLES

    await pg_db.create_all(*ACT2_TABLES, PaymentNote)
    note = await make_factory(PaymentNote)(pg_db, body="Verified card receipt")
    fetched = await pg_db.one(pgd.select(Payment).where(Payment.payment_id == note.payment_id))
    assert isinstance(fetched, CardPayment)
