"""Pure unit tests for `pgdorm.testing.make_factory()` and `Factory` (0 Docker, 0 mocking)."""

import copy
import gc
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network
from typing import overload
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm.testing import Factory, assert_matches, build, create, make_factory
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
    SecurityDeskLog,
    Species,
    SpeciesType,
    StayQuote,
    TaskKind,
)
from tests.test_support.model_fixtures import (
    ExtItemBase,
    MemberProfile,
    PaymentNote,
    ScalarTypeFixture,
    ScheduleBooking,
    ScheduleSlot,
    SlotHold,
)
from tests.test_support.rbac_fixtures import Document, DualDocLink, Workspace

pytestmark = pytest.mark.unit


class _MemoryTx:
    """In-memory write executor assigning synthetic identity PKs without PostgreSQL."""

    def __init__(self) -> None:
        self._ids: dict[tuple[str | None, str], int] = {}
        self.inserted: list[pgd.Table] = []

    @overload
    async def insert[R: pgd.Table](self, row: R) -> R: ...
    @overload
    async def insert[R: pgd.Table](self, row: Sequence[R]) -> list[R]: ...
    async def insert[R: pgd.Table](self, row: R | Sequence[R]) -> R | list[R]:
        if isinstance(row, Sequence):
            return [await self.insert(r) for r in row]
        cls = type(row)
        key = (cls.__pg_schema__, cls.__pg_table__)
        pk_cols = [c for c in cls.__pg_columns__.values() if c.primary_key and c.identity]
        hydrated = row
        if len(pk_cols) == 1 and getattr(row, pk_cols[0].name) is None:
            next_id = self._ids.get(key, 0) + 1
            self._ids[key] = next_id
            hydrated = copy.replace(row, **{pk_cols[0].name: next_id})
        self.inserted.append(hydrated)
        return hydrated


class _MemoryPool(_MemoryTx):
    """In-memory transactional pool recording how many transactions a factory opens."""

    def __init__(self) -> None:
        super().__init__()
        self.tx_count = 0

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[_MemoryTx]:
        self.tx_count += 1
        yield self


def test_build_scalars_constraints_typetables_sti_and_reset() -> None:
    dorm_f = make_factory(Dormitory)
    dorm_f.reset()
    assert isinstance(dorm_f, Factory)
    assert dorm_f.table is Dormitory

    d1 = dorm_f.build()
    d2 = dorm_f.build()
    assert d1.code != d2.code
    assert len(d1.code) <= 8
    assert len(d1.country) <= 2
    assert d1.region_id is None
    assert d1.opened_on == date(2026, 1, 1)
    assert d2.opened_on == date(2026, 1, 2)

    dorm_f.reset()
    d1_again = dorm_f.build()
    assert d1_again == d1

    # Room keeps table defaults (max_weight_kg=6000) and stays in CHECK range (max_guests=1).
    room_f = make_factory(Room)
    r1 = room_f.build()
    assert_matches(
        r1,
        max_weight_kg=6_000,
        max_guests=1,
        room_category_type_id=RoomCategory.BUNK,
        amenities=[],
        out_of_service=False,
    )

    # STI variants fix discriminators and synthesize required variant columns.
    cp = make_factory(CardPayment).build()
    assert cp.payment_method_type_id is PaymentMethod.CARD
    assert cp.card_last4 == "card_last4_1"
    ct = make_factory(CleaningTask).build()
    assert ct.task_kind_type_id is TaskKind.CLEANING

    # Two independent factories on the same table get distinct semantic emails (zero collisions).
    guest_f = make_factory(Guest)
    guest_f.reset()
    g1 = guest_f.build()
    g2 = build(Guest)
    assert g1.email == "u1@example.test"
    assert g2.email == "u2@example.test"
    assert g1.email != g2.email

    # FK aliases discoverability on Factory.
    assert make_factory(StayQuote).fk_aliases == ("dormitory", "guest", "rate_plan")
    assert make_factory(Booking).fk_aliases == ("dormitory", "primary_guest")
    assert guest_f.fk_aliases == ()

    # TypeTable, generated columns, Decimal(p, s), Range[date], Range[int], partition keys.
    ch = make_factory(Charge).build()
    assert ch.charge_kind_type_id is ChargeKind.NIGHTLY_RATE
    assert ch.unit_price == Decimal("1.00")
    assert ch.amount is None

    bk_f = make_factory(Booking)
    b1, b2 = bk_f.build(), bk_f.build()
    assert b1.stay.upper is not None
    assert b2.stay.lower is not None
    assert b1.stay.upper < b2.stay.lower
    assert b1.reference_code != b2.reference_code

    sh_f = make_factory(SlotHold)
    sh_f.reset()
    sh1, sh2 = sh_f.build(), sh_f.build()
    assert sh1.span == pgd.types.Range(lower=0, upper=5)
    assert sh2.span == pgd.types.Range(lower=10, upper=15)

    ev_f = make_factory(DoorEvent)
    ev_f.reset()
    ev = ev_f.build()
    assert ev.scanned_at == datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert ev.species_type_id is Species.SAVANNA
    assert ev.granted is False
    assert ev.weight_kg == 1.0

    # Full PG scalar codec synthesis on ScalarTypeFixture.
    sf = make_factory(ScalarTypeFixture)
    sf.reset()
    s1, s2 = sf.build(), sf.build()
    assert s1.raw_bytes == b"raw_bytes_1"
    assert isinstance(s1.external_uuid, UUID)
    assert s1.external_uuid != s2.external_uuid
    assert s1.starts_at == time(12, 0, 0)
    assert s1.naive_ts == datetime(2026, 1, 1, 12, 0, 0)
    assert s1.elapsed == timedelta(seconds=1)
    assert s1.calendar_span == pgd.types.Interval(days=1)
    assert s1.naive_window == pgd.types.Range(
        lower=datetime(2026, 1, 1, 12, 0, 0), upper=datetime(2026, 1, 1, 13, 0, 0)
    )
    assert s1.utc_window == pgd.types.Range(
        lower=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        upper=datetime(2026, 1, 1, 13, 0, 0, tzinfo=UTC),
    )
    assert s1.amount_band == pgd.types.Range(lower=Decimal(0), upper=Decimal(5))
    assert s1.labels == []
    assert s1.client_ip == IPv4Address("10.0.0.1")
    assert s1.subnet == IPv4Network("10.0.1.0/24")
    assert s1.location == pgd.types.Point(1.0, 0.0)
    assert s1.bounds == pgd.types.Box(pgd.types.Point(2.0, 1.0), pgd.types.Point(1.0, 0.0))
    assert s1.one_char == "1"
    assert s1.short_email == "e1@e.t"
    assert s1.tiny_email == "tin1"
    assert len(s1.tiny_email) <= 4
    assert s1.uniq_num == 1
    assert s2.uniq_num == 2
    assert s1.uniq_ratio == 1.0
    assert s2.uniq_ratio == 2.0
    assert s1.plain_dec == Decimal(1)
    assert s1.opt_note is None

    # MaxLen truncation when seq reaches 2+ digits on MaxLen(2) and MaxLen(1).
    for _ in range(10):
        s_hi = sf.build()
        d_hi = dorm_f.build()
    assert len(s_hi.one_char) == 1
    assert len(d_hi.country) <= 2


def test_build_defaults_callable_use_and_override_precedence() -> None:
    reg = Region(region_id=7, code="EU", name="Europe")
    dorm = Dormitory(
        dormitory_id=11,
        code="LIS",
        name="Lisbon",
        city="Lisbon",
        country="PT",
        timezone="Europe/Lisbon",
        opened_on=date(2025, 1, 1),
    )
    plan = RatePlan(rate_plan_id=22, dormitory_id=11, name="Summer")

    # Static defaults + callable defaults.
    dorm_static = make_factory(Dormitory, defaults={"country": "PT", "region": reg})
    assert dorm_static.build().region_id == 7
    assert dorm_static.build(region=None).region_id is None
    assert dorm_static.build(region_id=99).region_id == 99

    dorm_by_id = make_factory(Dormitory, defaults={"region_id": 5})
    assert dorm_by_id.build(region=reg).region_id == 7

    room_dyn = make_factory(Room, defaults=lambda n: {"number": f"R{n}", "floor": n})
    r1 = room_dyn.build(use=dorm)
    r2 = room_dyn.build(dormitory=dorm, floor=9)
    assert_matches(r1, dormitory_id=11, number="R1", floor=1)
    assert_matches(r2, dormitory_id=11, number="R2", floor=9)

    # Composite FK via use=(plan,) fills both dormitory_id and rate_plan_id; rate_plan=None clears.
    sq_f = make_factory(StayQuote)
    sq = sq_f.build(use=(plan,))
    assert_matches(sq, dormitory_id=11, rate_plan_id=22)
    sq_null = sq_f.build(dormitory=dorm, rate_plan=None)
    assert_matches(sq_null, dormitory_id=11, rate_plan_id=None)

    # Self-FK ignores use=(reg,) automatically, but honors explicit parent_region=reg.
    reg_f = make_factory(Region)
    assert reg_f.build(use=reg).parent_region_id is None
    assert reg_f.build(parent_region=reg).parent_region_id == 7


async def test_async_graph_creation_diamond_sharing_and_reuse() -> None:
    pool = _MemoryPool()

    # Diamond graph: RoomAssignment -> Room -> Dormitory AND Booking -> Dormitory shares ONE Dorm!
    ra_f = make_factory(RoomAssignment)
    ra = await ra_f(pool)
    assert pool.tx_count == 1
    dorms = [r for r in pool.inserted if isinstance(r, Dormitory)]
    rooms = [r for r in pool.inserted if isinstance(r, Room)]
    bookings = [r for r in pool.inserted if isinstance(r, Booking)]
    guests = [r for r in pool.inserted if isinstance(r, Guest)]
    assert len(dorms) == 1
    assert len(rooms) == 1
    assert len(bookings) == 1
    assert len(guests) == 1
    assert rooms[0].dormitory_id == dorms[0].dormitory_id
    assert bookings[0].dormitory_id == dorms[0].dormitory_id
    assert ra.room_id == rooms[0].room_id
    assert ra.booking_id == bookings[0].booking_id

    # Second call reuses cached auto-factories so ancestor sequences increment cleanly.
    ra2 = await ra_f(pool)
    assert ra2.room_id != ra.room_id
    dorms_after = [r for r in pool.inserted if isinstance(r, Dormitory)]
    assert len(dorms_after) == 2
    assert dorms_after[0].code != dorms_after[1].code

    # reset() also resets auto-created ancestor factories deterministically.
    ra_f.reset()
    tx1 = _MemoryTx()
    await ra_f(tx1)
    ra_f.reset()
    tx2 = _MemoryTx()
    await ra_f(tx2)
    dorm_tx1 = next(r for r in tx1.inserted if isinstance(r, Dormitory))
    dorm_tx2 = next(r for r in tx2.inserted if isinstance(r, Dormitory))
    assert dorm_tx1.code == dorm_tx2.code == "code_1"


async def test_nested_overrides_custom_factories_sti_composite_and_self_fk() -> None:
    pool = _MemoryPool()

    # Nested custom factories propagate transitively across levels.
    dorm_f = make_factory(Dormitory, defaults={"country": "PT"})
    room_f = make_factory(Room, defaults={"floor": 3}, factories={Dormitory: dorm_f})
    task_f = make_factory(CleaningTask, factories={Room: room_f})
    task = await task_f(pool, summary="Refresh hay")
    created_dorm = next(r for r in pool.inserted if isinstance(r, Dormitory))
    created_room = next(r for r in pool.inserted if isinstance(r, Room))
    assert created_dorm.country == "PT"
    assert created_room.floor == 3
    assert task.room_id == created_room.room_id

    # Nested dict overrides + explicit parent sharing on composite FK (StayQuote -> RatePlan).
    pool2 = _MemoryPool()
    sq_f = make_factory(StayQuote)
    sq = await sq_f(pool2, dormitory=created_dorm, rate_plan={"name": "Summer"})
    plan = next(r for r in pool2.inserted if isinstance(r, RatePlan))
    assert plan.dormitory_id == created_dorm.dormitory_id
    assert sq.dormitory_id == created_dorm.dormitory_id
    assert sq.rate_plan_id == plan.rate_plan_id

    # Nested override takes precedence over `use=` on overlapping composite FK columns.
    dorm_b = await create(pool2, Dormitory, code="DB")
    sq_b = await sq_f(pool2, use=created_dorm, rate_plan={"dormitory": dorm_b, "name": "Autumn"})
    assert sq_b.dormitory_id == dorm_b.dormitory_id

    # Self-FK explicit nested override creates parent -> child chain cleanly without false cycle.
    reg_f = make_factory(Region)
    pt = await reg_f(pool2, code="PT", parent_region={"code": "EU"})
    eu = next(r for r in pool2.inserted if isinstance(r, Region) and r.code == "EU")
    assert pt.parent_region_id == eu.region_id

    # Required TemporalForeignKey (ScheduleBooking -> ScheduleSlot).
    sb = await make_factory(ScheduleBooking)(pool2)
    slot = next(r for r in pool2.inserted if isinstance(r, ScheduleSlot))
    assert_matches(sb, resource_id=slot.resource_id, during=slot.during)

    # FK targeting STI root (PaymentNote -> Payment) auto-creates concrete STI variant CardPayment.
    note = await make_factory(PaymentNote)(pool2)
    pay = next(r for r in pool2.inserted if isinstance(r, CardPayment))
    assert note.payment_id == pay.payment_id

    # Custom factory keyed on STI root (Payment) overrides default variant choice.
    pool3 = _MemoryPool()
    note2 = await make_factory(PaymentNote, factories={Payment: make_factory(BankTransfer)})(pool3)
    bt = next(r for r in pool3.inserted if isinstance(r, BankTransfer))
    assert note2.payment_id == bt.payment_id

    # Dual FK to the same parent shares 1 Document and 1 Workspace by default.
    pool4 = _MemoryPool()
    link = await make_factory(DualDocLink)(pool4)
    assert link.primary_document_id == link.secondary_document_id
    assert sum(1 for r in pool4.inserted if isinstance(r, Document)) == 1
    assert sum(1 for r in pool4.inserted if isinstance(r, Workspace)) == 1

    # Deep 4-level 1:1 chain + partition-key FK + DoorEvent diamond.
    mb = await make_factory(MudBath)(pool4)
    assert mb.bath_id is not None
    ki = await make_factory(KeycardIssue)(pool4)
    assert ki.guest_id is not None
    sa = await make_factory(SecurityAlert)(pool4)
    assert sa.dormitory_id is not None
    gr = await make_factory(GuestReview)(pool4)
    assert gr.guest_id is not None
    rt = await make_factory(Rate)(pool4)
    assert rt.dormitory_id is not None
    fdn = await make_factory(FrontDeskNote)(pool4, use=created_dorm)
    assert fdn.dormitory_id == created_dorm.dormitory_id
    assert fdn.room_id is None


async def test_create_many_shared_and_unique_fks() -> None:
    pool = _MemoryPool()
    room_f = make_factory(Room)

    assert await room_f.create_many(pool, 0) == []
    assert pool.tx_count == 0

    # Nested dict override in create_many creates ONE shared Dormitory for all 3 rooms.
    rooms = await room_f.create_many(pool, 3, dormitory={"code": "LIS"})
    assert pool.tx_count == 1
    assert len(rooms) == 3
    dorms = [r for r in pool.inserted if isinstance(r, Dormitory)]
    assert len(dorms) == 1
    assert {r.dormitory_id for r in rooms} == {dorms[0].dormitory_id}
    assert len({r.number for r in rooms}) == 3

    # 1:1 unique FK (Bath -> RoomFixture): creates 3 distinct RoomFixtures sharing 1 Room & 1 Dorm!
    tx = _MemoryTx()
    baths = await make_factory(Bath).create_many(tx, 3)
    fixtures = [r for r in tx.inserted if isinstance(r, RoomFixture)]
    shared_rooms = [r for r in tx.inserted if isinstance(r, Room)]
    shared_dorms = [r for r in tx.inserted if isinstance(r, Dormitory)]
    assert len(baths) == 3
    assert len(fixtures) == 3
    assert len({b.room_fixture_id for b in baths}) == 3
    assert len(shared_rooms) == 1
    assert len(shared_dorms) == 1

    # All-FK composite Unique (BookingGuest): creates 3 distinct Guests for one shared Booking!
    pool2 = _MemoryPool()
    b1 = await make_factory(Booking)(pool2)
    bgs = await make_factory(BookingGuest).create_many(pool2, 3, booking=b1)
    assert len(bgs) == 3
    assert {bg.booking_id for bg in bgs} == {b1.booking_id}
    assert len({bg.guest_id for bg in bgs}) == 3

    # Per-row override dicts in create_many + build_many (shared parents + per-row overrides).
    pool3 = _MemoryPool()
    assert await room_f.create_many(pool3, []) == []
    assert room_f.build_many(0) == []
    assert room_f.build_many([]) == []
    assert pool3.tx_count == 0

    hetero_rooms = await room_f.create_many(
        pool3,
        [{"number": "201", "floor": 2}, {"number": "202", "floor": 3}],
        dormitory={"code": "OPO"},
    )
    assert pool3.tx_count == 1
    assert_matches(
        hetero_rooms,
        [
            {"number": "201", "floor": 2},
            {"number": "202", "floor": 3},
        ],
    )
    assert len({r.dormitory_id for r in hetero_rooms}) == 1

    built_batch = room_f.build_many(
        [{"number": "301"}, {"number": "302", "floor": 4}],
        use=dorms[0],
        floor=3,
    )
    assert_matches(
        built_batch,
        [
            {"dormitory_id": dorms[0].dormitory_id, "number": "301", "floor": 3},
            {"dormitory_id": dorms[0].dormitory_id, "number": "302", "floor": 4},
        ],
    )
    assert len(room_f.build_many(2, use=dorms[0])) == 2

    # 1-RTT parentless fast path: one-shot create() skips transaction when 0 parents are created.
    fast_pool = _MemoryPool()
    d_fast = await create(fast_pool, Dormitory, code="FAST")
    r_fast = await create(fast_pool, Room, use=d_fast, number="101")
    assert fast_pool.tx_count == 0
    assert r_fast.dormitory_id == d_fast.dormitory_id

    # Creating a row that requires a missing parent opens 1 atomic transaction.
    await create(fast_pool, Room, number="102")
    assert fast_pool.tx_count == 1
    await create(fast_pool, Dormitory, region={"code": "IB"})
    assert fast_pool.tx_count == 2


async def test_validation_and_error_guardrails() -> None:
    pool = _MemoryPool()
    dorm = await make_factory(Dormitory)(pool)
    guest = await make_factory(Guest)(pool)
    room_f = make_factory(Room)

    # Target table validation.
    with pytest.raises(TypeError, match="TypeTable"):
        make_factory(SpeciesType)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        make_factory(pgd.Table)
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        make_factory("not_a_table")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="abstract table"):
        make_factory(SecurityDeskLog)
    with pytest.raises(TypeError, match=r"STI root table.*CardPayment"):
        make_factory(Payment)
    with pytest.raises(TypeError, match="STI root table 'ExtItemBase'"):
        make_factory(ExtItemBase)

    # defaults & factories validation.
    with pytest.raises(TypeError, match="defaults must be a Mapping"):
        make_factory(Dormitory, defaults=123)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="defaults callable must return a Mapping"):
        make_factory(Dormitory, defaults=lambda _n: "bad").build()  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="factories= expects a Mapping"):
        make_factory(Room, factories="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="factories= keys must be concrete"):
        make_factory(Room, factories={int: room_f})  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="factories= values must be Factory"):
        make_factory(Room, factories={Dormitory: "bad"})  # ty: ignore[invalid-argument-type]

    # Unsupported scalar type synthesis (typed JSONB without default).
    with pytest.raises(TypeError, match=r"Cannot synthesize default for member_profile\.prefs"):
        make_factory(MemberProfile).build()

    # Override keys (with and without FK alias hints), conflicts, type mismatches, and use= checks.
    with pytest.raises(TypeError, match=r"unexpected override key.*valid FK aliases: dormitory"):
        room_f.build(no_such_col=1)
    with pytest.raises(TypeError, match="unexpected override key") as guest_exc:
        make_factory(Guest).build(no_such_col=1)
    assert "valid FK aliases" not in str(guest_exc.value)
    with pytest.raises(ValueError, match="Conflicting overrides"):
        room_f.build(dormitory=dorm, dormitory_id=1)
    with pytest.raises(TypeError, match=r"expects a scalar value.*pass dormitory="):
        room_f.build(dormitory_id=dorm)
    with pytest.raises(TypeError, match="expects a scalar value"):
        make_factory(Dormitory).build(name=dorm)
    with pytest.raises(TypeError, match="did you mean 'dormitory_id'=123"):
        room_f.build(dormitory=123)
    with pytest.raises(TypeError, match="expects a 'dormitory' Table instance, got Guest"):
        room_f.build(dormitory=guest)
    with pytest.raises(ValueError, match="is None; persist the parent row"):
        room_f.build(dormitory=make_factory(Dormitory).build())
    with pytest.raises(ValueError, match="non-nullable and cannot be None"):
        room_f.build(dormitory=None)
    with pytest.raises(TypeError, match=r"build\(\) does not support nested dict"):
        room_f.build(dormitory={"code": "LIS"})

    # Conflicting column value across composite + single FK parents.
    dorm2 = await make_factory(Dormitory)(pool)
    plan2 = await make_factory(RatePlan)(pool, dormitory=dorm2)
    with pytest.raises(ValueError, match=r"Conflicting value for StayQuote\.dormitory_id"):
        make_factory(StayQuote).build(dormitory=dorm, rate_plan=plan2)

    # use= validation.
    with pytest.raises(TypeError, match=r"use= expects a pg\.Table"):
        room_f.build(use="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"use= entries must be pg\.Table"):
        room_f.build(use=(dorm, "bad"))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="Duplicate parent table 'Dormitory'"):
        room_f.build(use=(dorm, dorm2))

    # create_many / build_many count_or_rows validation.
    with pytest.raises(ValueError, match="non-negative int"):
        await room_f.create_many(pool, -1)
    with pytest.raises(TypeError, match="non-negative int or sequence of mappings"):
        await room_f.create_many(pool, True)
    with pytest.raises(TypeError, match="non-negative int or sequence of mappings"):
        room_f.build_many("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="row overrides must be Mapping"):
        room_f.build_many([123])  # ty: ignore[invalid-argument-type]


@pytest.mark.negative_guardrail
async def test_circular_required_self_fk_raises() -> None:
    class RequiredSelfNode(pgd.Table, schema="factory_guard"):
        required_self_node_id: pgd.Col[int] = pgd.pk()
        parent_required_self_node_id: pgd.Col[int] = pgd.self_fk(
            on_delete=pgd.enums.OnDelete.RESTRICT
        )

    pool = _MemoryPool()
    with pytest.raises(ValueError, match="Circular required foreign key"):
        await make_factory(RequiredSelfNode)(pool)


@pytest.mark.negative_guardrail
async def test_circular_required_mutual_fk_raises() -> None:
    class CycleLeft(pgd.Table, schema="factory_guard"):
        cycle_left_id: pgd.Col[int] = pgd.pk()
        cycle_right_id: pgd.Col[int] = pgd.col()

    class CycleRight(pgd.Table, schema="factory_guard"):
        cycle_right_id: pgd.Col[int] = pgd.pk()
        cycle_left_id: pgd.Col[int] = pgd.fk(CycleLeft, on_delete=pgd.enums.OnDelete.RESTRICT)

    # Wire CycleLeft -> CycleRight via resolved FK metadata to simulate a deferrable mutual cycle.
    CycleLeft.__pg_resolved_fks__ = (
        copy.replace(
            CycleRight.__pg_resolved_fks__[0],
            columns=("cycle_right_id",),
            ref_table=CycleRight.__pg_table__,
            ref_columns=("cycle_right_id",),
        ),
    )
    pool = _MemoryPool()
    with pytest.raises(ValueError, match="Circular required foreign key"):
        await make_factory(CycleLeft)(pool)


@pytest.mark.negative_guardrail
async def test_unregistered_sti_root_and_missing_or_ambiguous_parent_guardrails() -> None:
    class OrphanItemChild(pgd.Table, schema="factory_guard"):
        orphan_item_child_id: pgd.Col[int] = pgd.pk()
        ext_item_base_id: pgd.Col[int] = pgd.fk(ExtItemBase, on_delete=pgd.enums.OnDelete.CASCADE)

    pool = _MemoryPool()
    with pytest.raises(ValueError, match="no concrete STI variants are registered"):
        await make_factory(OrphanItemChild)(pool)


@pytest.mark.negative_guardrail
async def test_gc_collected_parent_table_raises_clear_error() -> None:
    def _make_orphan_child() -> type[pgd.Table]:
        class EphemeralParent(pgd.Table, schema="factory_guard"):
            ephemeral_parent_id: pgd.Col[int] = pgd.pk()

        class EphemeralChild(pgd.Table, schema="factory_guard"):
            ephemeral_child_id: pgd.Col[int] = pgd.pk()
            ephemeral_parent_id: pgd.Col[int] = pgd.fk(
                EphemeralParent, on_delete=pgd.enums.OnDelete.CASCADE
            )

        return EphemeralChild

    child_cls = _make_orphan_child()
    gc.collect()
    pool = _MemoryPool()
    with pytest.raises(ValueError, match="Cannot resolve FK parent"):
        await make_factory(child_cls)(pool)


@pytest.mark.negative_guardrail
async def test_duplicate_parent_class_name_disambiguation_and_alias_collision() -> None:
    class DupHost(pgd.Table, schema="factory_dup"):
        dup_host_id: pgd.Col[int] = pgd.pk()
        label: pgd.Col[str]

    def _second_dup_host() -> type[pgd.Table]:
        class DupHost(pgd.Table, schema="factory_dup"):
            dup_host_id: pgd.Col[int] = pgd.pk()
            label: pgd.Col[str]

        return DupHost

    _kept = _second_dup_host()

    class DupChild(pgd.Table, schema="factory_dup"):
        dup_child_id: pgd.Col[int] = pgd.pk()
        # Column literally named `dup_host` forces `_pick_fk_alias` collision fallback.
        dup_host: pgd.Col[str]
        dup_host_id: pgd.Col[int] = pgd.fk(
            DupHost, on_delete=pgd.enums.OnDelete.CASCADE, unique=True
        )

    pool = _MemoryPool()
    dup_f = make_factory(DupChild)
    child = await dup_f(pool)
    assert child.dup_host_id is not None
    batch = await dup_f.create_many(pool, 2)
    assert len({r.dup_host_id for r in batch}) == 2
    assert _kept.__pg_table__ == "dup_host"
    with pytest.raises(TypeError, match="expects a scalar value"):
        dup_f.build(dup_host=DupHost(label="x"))
