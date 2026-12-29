from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import pytest
from pydantic import BaseModel, computed_field

import pgdorm as pgd
from pgdorm.migrate import AlterColumnType, apply_ddl
from pgdorm.testing import TestDB, assert_matches, contains, create, instance_of, is_, make_factory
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
    RoomCategoryType,
    SpeciesType,
    Task,
    TaskKindType,
)


async def test_nested_table_projections_live(dorm_db: TestDB) -> None:
    dorm = await create(dorm_db, Dormitory, code="LIS-N")
    room_busy, room_idle = await make_factory(Room).create_many(
        dorm_db, [{"number": "301"}, {"number": "302"}], dormitory=dorm
    )
    await create(dorm_db, CleaningTask, room=room_busy, summary="Deep trunk wash", extra_towels=4)
    jumbo, pip = await make_factory(Guest).create_many(
        dorm_db, [{"first_name": "Jumbo"}, {"first_name": "Pip"}]
    )
    b1, b2, _b3 = await make_factory(Booking).create_many(
        dorm_db,
        [
            {
                "primary_guest": jumbo,
                "stay": pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                "reference_code": "NEST-01",
            },
            {"primary_guest": jumbo, "reference_code": "NEST-02"},
            {"primary_guest": pip, "reference_code": "NEST-03"},
        ],
        dormitory=dorm,
    )
    await create(dorm_db, BookingGuest, booking=b1, guest=pip)
    await create(
        dorm_db,
        RoomAssignment,
        booking=b1,
        room=room_busy,
        stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
    )
    await create(
        dorm_db,
        BankTransfer,
        booking=b1,
        amount=Decimal("320.00"),
        iban="PT50000201231234567890154",
    )
    await create(dorm_db, CardPayment, booking=b2, amount=Decimal("180.00"), card_last4="4242")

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
        pgd.select(Booking)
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
    assert_matches(
        full_rows,
        [
            {
                "booking": instance_of(Booking, reference_code="NEST-01"),
                "dormitory": instance_of(Dormitory, code="LIS-N"),
                "lead": instance_of(Guest, first_name="Jumbo"),
                "companion": instance_of(Guest, first_name="Pip"),
                "room": instance_of(Room, number="301"),
                "payment": instance_of(BankTransfer, iban="PT50000201231234567890154"),
                "status": is_(BookingStatusType.CONFIRMED),
                "nights": 3,
            },
            {
                "companion": None,
                "room": None,
                "payment": instance_of(CardPayment, card_last4="4242"),
            },
            {"companion": None, "room": None, "payment": None},
        ],
    )
    assert_matches(
        full_rows[0].model_dump_json(),
        ~contains("PT50000201231234567890154") & contains('"iban":"<redacted>"'),
    )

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
    assert_matches(
        deep_bm[0],
        party={"lead": {"first_name": "Jumbo"}, "extra": {"companion": {"first_name": "Pip"}}},
    )
    assert_matches(deep_bm[1], party={"extra": {"companion": None}}, room_slot=None)

    deep_nt = await dorm_db.all(base_q.into(_OuterNT))
    assert_matches(deep_nt[0], assigned={"room": {"number": "301"}})
    assert_matches(deep_nt[1], assigned=None)

    # CTI joined subtype (CleaningTask) + optional TypeTable via LEFT JOIN chain.
    CT = CleaningTask.alias("ct")

    class _RoomOpsView(BaseModel):
        room: Room
        cleaning: CleaningTask | None
        booking: Booking | None
        status: BookingStatusType | None

    room_rows = await dorm_db.all(
        pgd.select(Room)
        .left_join(CT)
        .left_join(RoomAssignment)
        .left_join(Booking, via=RoomAssignment.booking_id)
        .left_join(BookingStatusType, via=Booking.booking_status_type_id)
        .order_by(Room.room_id.asc())
        .into(_RoomOpsView)
    )
    assert_matches(
        room_rows,
        [
            {
                "room": {"room_id": room_busy.room_id},
                "cleaning": instance_of(CleaningTask, summary="Deep trunk wash", extra_towels=4),
                "status": is_(BookingStatusType.CONFIRMED),
            },
            {
                "room": {"room_id": room_idle.room_id},
                "cleaning": None,
                "booking": None,
                "status": None,
            },
        ],
    )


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
    dorm = await create(pg_db, Dormitory, code="DRF-1")
    await create(pg_db, Booking, dormitory=dorm, reference_code="DRF-B1")
    room = await create(pg_db, Room, dormitory=dorm, number="101")

    # 1. Runtime Rust non-optional all-NULL guards for Table and TypeTable slices.
    class _RoomWithOptBooking(BaseModel):
        room: Room
        booking: Booking | None
        status: BookingStatusType | None

    q_null = (
        pgd.select(Room)
        .left_join(RoomAssignment)
        .left_join(Booking, via=RoomAssignment.booking_id)
        .left_join(BookingStatusType, via=Booking.booking_status_type_id)
        .into(_RoomWithOptBooking)
    )
    compiled_null = pg_db._compile(q_null)
    import importlib
    from dataclasses import replace as _dc_replace
    from typing import Any

    from pgdorm.query._internal import NestedIntoPlan, NestedIntoTarget, NestedScalarSlot

    assert isinstance(q_null._into, NestedIntoTarget)
    orig_plan = q_null._into.plan
    # Flip booking field's optional flag to False to verify typed all-NULL guard.
    exec_mod: Any = importlib.import_module("pgdorm.runtime._exec")

    async def _exec_hydrated(compiled: Any, carrier: Any) -> object:
        res = await exec_mod.execute_standalone_compiled(pg_db._engine, compiled)
        return exec_mod.hydrate_result(res, carrier)

    strict_booking_children = tuple(
        (n, _dc_replace(c, optional=False) if n == "booking" else c) for n, c in orig_plan.children
    )
    strict_booking_target = NestedIntoTarget(
        plan=_dc_replace(orig_plan, children=strict_booking_children)
    )
    with pytest.raises(ValueError, match="Non-optional nested table field Booking"):
        await _exec_hydrated(compiled_null, strict_booking_target)

    strict_status_children = tuple(
        (n, _dc_replace(c, optional=False) if n == "status" else c) for n, c in orig_plan.children
    )
    strict_status_target = NestedIntoTarget(
        plan=_dc_replace(orig_plan, children=strict_status_children)
    )
    with pytest.raises(ValueError, match="Non-optional nested TypeTable field BookingStatusType"):
        await _exec_hydrated(compiled_null, strict_status_target)

    # 2. TypeTable OID drift guard (wire text column where int4 TypeTable PK is expected).
    bad_tt_child = NestedIntoPlan(
        model_cls=BookingStatusType,
        is_table=True,
        optional=False,
        presence_indices=(0,),
        scalars=(NestedScalarSlot(field_name="booking_status_type_id", col_index=0),),
        children=(),
    )
    bad_tt_target = NestedIntoTarget(
        plan=NestedIntoPlan(
            model_cls=_RoomWithOptBooking,
            is_table=False,
            optional=False,
            presence_indices=(),
            scalars=(),
            children=(("status", bad_tt_child),),
        )
    )
    compiled_text = pg_db._compile(pgd.select(Room).columns(Room.number))
    with pytest.raises(ValueError, match="Schema drift hydrating TypeTable BookingStatusType"):
        await _exec_hydrated(compiled_text, bad_tt_target)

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
        await pg_db.all(pgd.select(Booking).join(Dormitory).into(_BookingDorm))
    assert room.number == "101"
