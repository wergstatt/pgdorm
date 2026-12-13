from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, NamedTuple, Self, assert_type

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, model_validator

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.migrate import AlterColumnType, apply_ddl
from pgdorm.query import compile_pydantic_tuple_validator
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingChannelType,
    BookingGuest,
    BookingStatusType,
    CardPayment,
    Charge,
    ChargeKind,
    CleaningTask,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    LoyaltyTier,
    LoyaltyTierType,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    Species,
    SpeciesType,
    Task,
    TaskKind,
    TaskKindType,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestCard:
    guest_id: int
    first_name: str


class _ReviewLineNT(NamedTuple):
    first_name: str
    title: str
    score: Decimal


class _GuestScoreModel(BaseModel):
    first_name: str
    review_count: int
    total_score: Decimal


class _InsertedReviewRef(NamedTuple):
    guest_review_id: int
    title: str


class _NameOnly(NamedTuple):
    first_name: str


async def test_into_named_projections_end_to_end(dorm_db: TestDB) -> None:
    alice = await dorm_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="alice@savanna.org",
                first_name="Alice",
                last_name="Savanna",
                loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
            )
        )
        .returning(Guest)
    )
    bob = await dorm_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="bob@savanna.org",
                first_name="Bob",
                last_name="Savanna",
                loyalty_tier_type_id=LoyaltyTier.CALF,
            )
        )
        .returning(Guest)
    )

    # 1. Returning.into(NamedTuple)
    inserted_ref = await dorm_db.one(
        pg.insert(GuestReview)
        .values(
            GuestReview(
                guest_id=alice.guest_id,
                title="BOOK-1",
                body="Quiet mud bath",
                score=Decimal("4.5"),
            )
        )
        .returning(GuestReview.guest_review_id, GuestReview.title)
        .into(_InsertedReviewRef)
    )
    assert_type(inserted_ref, _InsertedReviewRef)
    assert inserted_ref.title == "BOOK-1"

    await dorm_db.execute(
        pg.insert_many(
            GuestReview,
            [
                GuestReview(
                    guest_id=alice.guest_id,
                    title="MUG-2",
                    body="Warm shower",
                    score=Decimal("3.5"),
                ),
                GuestReview(
                    guest_id=bob.guest_id,
                    title="PEN-3",
                    body="Fresh peanuts",
                    score=Decimal("5.0"),
                ),
            ],
        )
    )

    # 2. Single-table auto-projection into @dataclass (emits ONLY declared fields, zero over-fetch!)
    q_cards = pg.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestCard)
    assert_type(q_cards, pgt.Select[_GuestCard])
    compiled_cards = pg.compile(q_cards)
    assert '"email"' not in compiled_cards.sql
    assert '"last_name"' not in compiled_cards.sql
    cards = await dorm_db.all(q_cards)
    assert_type(cards, list[_GuestCard])
    assert cards == [
        _GuestCard(guest_id=alice.guest_id, first_name="Alice"),
        _GuestCard(guest_id=bob.guest_id, first_name="Bob"),
    ]

    # 3. Explicit multi-table join projection into NamedTuple + ReadPool + PreparedQuery + Stream
    q_lines = (
        pg.select(GuestReview)
        .join(Guest, require_using=True)
        .columns(Guest.first_name, GuestReview.title, GuestReview.score)
        .order_by(GuestReview.guest_review_id.asc())
        .into(_ReviewLineNT)
    )
    assert_type(q_lines, pgt.Select[_ReviewLineNT])
    ro = dorm_db.read_only()
    lines = await ro.all(q_lines)
    assert_type(lines, list[_ReviewLineNT])
    assert lines == [
        _ReviewLineNT(first_name="Alice", title="BOOK-1", score=Decimal("4.5")),
        _ReviewLineNT(first_name="Alice", title="MUG-2", score=Decimal("3.5")),
        _ReviewLineNT(first_name="Bob", title="PEN-3", score=Decimal("5.0")),
    ]

    pq_cards = pg.prepare(
        pg.select(Guest)
        .where(Guest.loyalty_tier_type_id == pg.param("tier", LoyaltyTier))
        .into(_GuestCard)
    )
    pro_cards = await ro.all(pq_cards.bind(LoyaltyTier.MATRIARCH))
    assert_type(pro_cards, list[_GuestCard])
    assert pro_cards == [_GuestCard(guest_id=alice.guest_id, first_name="Alice")]

    streamed: list[_GuestCard] = []
    async for batch in ro.stream(q_cards, batch_size=1):
        assert_type(batch, list[_GuestCard])
        streamed.extend(batch)
    assert streamed == cards

    # 4. Aggregate projection into Pydantic BaseModel (calls model_validate) + pipeline
    q_spend = (
        pg.select(GuestReview)
        .join(Guest, require_using=True)
        .columns(
            Guest.first_name,
            pg.count(GuestReview.guest_review_id).alias("review_count"),
            pg.sum(GuestReview.score).alias("total_score"),
        )
        .group_by(Guest.first_name)
        .order_by(Guest.first_name.asc())
        .into(_GuestScoreModel)
    )
    async with dorm_db.pipeline() as pipe:
        h_spend = pipe.add(q_spend)
    spend = h_spend.all()
    assert_type(spend, list[_GuestScoreModel])
    assert spend == [
        _GuestScoreModel(first_name="Alice", review_count=2, total_score=Decimal("8.0")),
        _GuestScoreModel(first_name="Bob", review_count=1, total_score=Decimal("5.0")),
    ]

    # 5. SetOp.into(Model) & WithQuery.into(Model)
    q_union = (
        pg.union(
            pg.select(Guest)
            .columns(Guest.first_name)
            .where(Guest.loyalty_tier_type_id == LoyaltyTier.MATRIARCH),
            pg.select(Guest)
            .columns(Guest.first_name)
            .where(Guest.loyalty_tier_type_id == LoyaltyTier.CALF),
        )
        .order_by(pg.col_ref("first_name").asc())
        .into(_NameOnly)
    )
    assert await ro.all(q_union) == [_NameOnly(first_name="Alice"), _NameOnly(first_name="Bob")]

    c_pro = pg.cte("c_pro", pg.select(Guest).columns(Guest.first_name))
    q_with = pg.with_(
        c_pro,
        query=pg.select(c_pro)
        .columns(c_pro.col("first_name"))
        .order_by(c_pro.col("first_name").asc()),
    ).into(_NameOnly)
    assert await ro.all(q_with) == [_NameOnly(first_name="Alice"), _NameOnly(first_name="Bob")]

    # 6. Duplicate wire column names raise ValueError from Rust hydrator
    with pytest.raises(ValueError, match="Duplicate column name"):
        await ro.all(pg.select(Guest).columns(Guest.first_name, Guest.first_name).into(_NameOnly))


def test_into_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _BadFieldDto:
        guest_id: int
        nonexistent_col: str

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pg.select(Guest).into(Guest)
    with pytest.raises(
        TypeError, match=r"requires a @dataclass, NamedTuple, or Pydantic BaseModel"
    ):
        pg.select(Guest).into(int)
    with pytest.raises(pg.QueryBuildError, match="do not exist on Guest"):
        pg.select(Guest).into(_BadFieldDto)


@dataclass(frozen=True, slots=True)
class _RegionCard:
    region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormCard:
    dormitory_id: int
    name: str
    region: _RegionCard


@dataclass(frozen=True, slots=True)
class _ChargeCard:
    charge_id: int
    unit_price: Decimal


@dataclass(frozen=True, slots=True)
class _BookingSummary:
    booking_id: int
    guest: _GuestCard
    dormitory: _DormCard
    charge: _ChargeCard | None


async def test_into_nested_multi_hop_and_left_join_end_to_end(dorm_db: TestDB) -> None:
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="SAV", name="Savanna")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="BAO",
                name="Baobab Hall",
                city="Maun",
                country="BW",
                timezone="Africa/Gaborone",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    alice = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="alice@savanna.org", first_name="Alice", last_name="Savanna"))
        .returning(Guest)
    )
    bob = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="bob@savanna.org", first_name="Bob", last_name="Savanna"))
        .returning(Guest)
    )
    stay_paid = await dorm_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=alice.guest_id,
                stay=pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 5)),
                reference_code="DORM-BAO-001",
            )
        )
        .returning(Booking)
    )
    stay_unpaid = await dorm_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=bob.guest_id,
                stay=pg.Range(lower=date(2026, 6, 6), upper=date(2026, 6, 9)),
                reference_code="DORM-BAO-002",
            )
        )
        .returning(Booking)
    )
    charge = await dorm_db.one(
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=stay_paid.booking_id,
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description="4 nights",
                unit_price=Decimal("99.50"),
            )
        )
        .returning(Charge)
    )

    q = (
        pg.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Region)
        .join(Charge, kind=pg.enums.JoinKind.LEFT)
        .order_by(Booking.booking_id.asc())
        .into(_BookingSummary)
    )
    assert_type(q, pgt.Select[_BookingSummary])

    async with dorm_db.trace() as tr:
        rows = await dorm_db.all(q)
    assert tr.rtts == 1
    assert_type(rows, list[_BookingSummary])
    expected_dorm = _DormCard(
        dormitory_id=dorm.dormitory_id,
        name="Baobab Hall",
        region=_RegionCard(region_id=reg.region_id, name="Savanna"),
    )
    assert rows == [
        _BookingSummary(
            booking_id=stay_paid.booking_id,
            guest=_GuestCard(guest_id=alice.guest_id, first_name="Alice"),
            dormitory=expected_dorm,
            charge=_ChargeCard(charge_id=charge.charge_id, unit_price=Decimal("99.50")),
        ),
        _BookingSummary(
            booking_id=stay_unpaid.booking_id,
            guest=_GuestCard(guest_id=bob.guest_id, first_name="Bob"),
            dormitory=expected_dorm,
            charge=None,
        ),
    ]


class _NoDictGuardMixin:
    """Proves Rust hydration took the compiled tuple path, never `model_validate(dict)`."""

    @classmethod
    def model_validate(cls, obj: Any, **kwargs: Any) -> Any:
        del obj, kwargs
        raise AssertionError(
            f"{cls.__name__}.model_validate should not be called on tuple-eligible Pydantic model"
        )


class _GuestTupleBM(_NoDictGuardMixin, BaseModel):
    guest_id: int
    first_name: str


class _DormTupleBM(_NoDictGuardMixin, BaseModel):
    dormitory_id: int
    name: str


class _ChargeTupleBM(_NoDictGuardMixin, BaseModel):
    charge_id: int
    unit_price: Decimal


class _BookingTupleBM(_NoDictGuardMixin, BaseModel):
    booking_id: int
    guest: _GuestTupleBM
    dormitory: _DormTupleBM
    charge: _ChargeTupleBM | None


class _AfterCheckedBM(_NoDictGuardMixin, BaseModel):
    guest_id: int
    first_name: str

    @model_validator(mode="after")
    def _reject_bob(self) -> Self:
        if self.first_name == "Bob":
            raise ValueError("bob blocked by after validator")
        return self


class _BeforeFallbackBM(BaseModel):
    guest_id: int
    first_name: str

    @model_validator(mode="before")
    @classmethod
    def _upper_name(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("first_name"), str):
            return {**data, "first_name": data["first_name"].upper()}
        return data


class _AliasFallbackBM(BaseModel):
    gid: int = Field(alias="guest_id")
    label: str = Field(alias="first_name")


class _ExtraAllowFallbackBM(BaseModel):
    model_config = ConfigDict(extra="allow")
    guest_id: int


class _DefaultSubsetFallbackBM(BaseModel):
    guest_id: int
    first_name: str
    tag: str = "default-tag"


async def test_pydantic_tuple_hydration_flat_nested_and_fallbacks(dorm_db: TestDB) -> None:
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="SAV", name="Savanna")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="BAO",
                name="Baobab Hall",
                city="Maun",
                country="BW",
                timezone="Africa/Gaborone",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    alice, bob = await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="alice.tup@savanna.org",
                    first_name="Alice",
                    last_name="Savanna",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                ),
                Guest(
                    email="bob.tup@savanna.org",
                    first_name="Bob",
                    last_name="Savanna",
                    loyalty_tier_type_id=LoyaltyTier.CALF,
                ),
            ],
        ).returning(Guest)
    )
    stay_paid, stay_unpaid = await dorm_db.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=alice.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="TUP-1",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bob.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 5), upper=date(2026, 7, 7)),
                    reference_code="TUP-2",
                ),
            ],
        ).returning(Booking)
    )
    charge = await dorm_db.one(
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=stay_paid.booking_id,
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description="Peanuts",
                quantity=2,
                unit_price=Decimal("12.50"),
            )
        )
        .returning(Charge)
    )

    # 1. Flat .into(PydanticModel) uses compiled tuple SchemaValidator (zero dict / model_validate).
    flat_q = pg.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestTupleBM)
    flat_rows = await dorm_db.all(flat_q)
    assert flat_rows == [
        _GuestTupleBM(guest_id=alice.guest_id, first_name="Alice"),
        _GuestTupleBM(guest_id=bob.guest_id, first_name="Bob"),
    ]
    # Second execution hits the cached (model_cls, field_order) SchemaValidator.
    hits_before = compile_pydantic_tuple_validator.cache_info().hits
    assert await dorm_db.all(flat_q) == flat_rows
    assert compile_pydantic_tuple_validator.cache_info().hits > hits_before

    # 2. Nested .into(PydanticModel) uses compiled tuple SchemaValidator at every level (0 dicts).
    nested_q = (
        pg.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Charge, kind=pg.enums.JoinKind.LEFT)
        .order_by(Booking.booking_id.asc())
        .into(_BookingTupleBM)
    )
    nested_rows = await dorm_db.all(nested_q)
    assert nested_rows == [
        _BookingTupleBM(
            booking_id=stay_paid.booking_id,
            guest=_GuestTupleBM(guest_id=alice.guest_id, first_name="Alice"),
            dormitory=_DormTupleBM(dormitory_id=dorm.dormitory_id, name="Baobab Hall"),
            charge=_ChargeTupleBM(charge_id=charge.charge_id, unit_price=Decimal("12.50")),
        ),
        _BookingTupleBM(
            booking_id=stay_unpaid.booking_id,
            guest=_GuestTupleBM(guest_id=bob.guest_id, first_name="Bob"),
            dormitory=_DormTupleBM(dormitory_id=dorm.dormitory_id, name="Baobab Hall"),
            charge=None,
        ),
    ]

    # 3. @model_validator(mode="after") still runs on the tuple path and raises ValidationError.
    with pytest.raises(ValidationError, match="bob blocked by after validator"):
        await dorm_db.all(pg.select(Guest).order_by(Guest.guest_id.asc()).into(_AfterCheckedBM))

    # 4. Models with before validators, aliases, extra="allow", and default subsets work cleanly.
    before_rows = await dorm_db.all(
        pg.select(Guest).order_by(Guest.guest_id.asc()).into(_BeforeFallbackBM)
    )
    assert [r.first_name for r in before_rows] == ["ALICE", "BOB"]

    alias_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_AliasFallbackBM)
    )
    assert [(r.gid, r.label) for r in alias_rows] == [
        (alice.guest_id, "Alice"),
        (bob.guest_id, "Bob"),
    ]

    extra_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_ExtraAllowFallbackBM)
    )
    assert extra_rows[0].model_extra == {"first_name": "Alice"}

    subset_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_DefaultSubsetFallbackBM)
    )
    assert [r.tag for r in subset_rows] == ["default-tag", "default-tag"]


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


async def test_returning_into_across_all_dml_live(dorm_db: TestDB) -> None:
    class _GuestStrictBM(BaseModel):
        model_config = ConfigDict(extra="forbid")

        guest_id: int
        email: str
        full_name: str

    @dataclass(frozen=True, slots=True)
    class _GuestReceiptDC:
        guest_id: int
        first_name: str

    class _GuestWrapBM(BaseModel):
        guest: Guest

    class _MergeOutNT(NamedTuple):
        merge_action: str
        guest_id: int
        first_name: str

    # INSERT ... RETURNING Table -> .into(BaseModel(extra="forbid")) & .into(TableWrapper)
    g1 = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="ret1@dorm.pt", first_name="Kofi", last_name="Herd"))
        .returning(Guest)
        .into(_GuestStrictBM)
    )
    assert_type(g1, _GuestStrictBM)
    assert g1.full_name == "Kofi Herd"

    g2_wrap = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="ret2@dorm.pt", first_name="Amina", last_name="Herd"))
        .returning(Guest)
        .into(_GuestWrapBM)
    )
    assert_type(g2_wrap, _GuestWrapBM)
    assert isinstance(g2_wrap.guest, Guest)
    assert g2_wrap.guest.email == "ret2@dorm.pt"

    # UPDATE ... RETURNING Table -> .into(dataclass), plus 0-row one_or_none() / all()
    upd = await dorm_db.one(
        pg.update(Guest)
        .set(first_name="Kofi II")
        .where(Guest.guest_id == g1.guest_id)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert_type(upd, _GuestReceiptDC)
    assert upd == _GuestReceiptDC(guest_id=g1.guest_id, first_name="Kofi II")

    miss_upd = (
        pg.update(Guest)
        .set(first_name="Ghost")
        .where(Guest.guest_id == -999)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert await dorm_db.one_or_none(miss_upd) is None
    assert await dorm_db.all(miss_upd) == []

    # MERGE ... RETURNING Table -> .into(BaseModel) & explicit RETURNING -> .into(NamedTuple)
    merged = await dorm_db.all(
        pg.merge(Guest)
        .using_rows(
            [
                Guest(email="ret1@dorm.pt", first_name="Kofi III", last_name="Herd"),
                Guest(email="ret3@dorm.pt", first_name="Zuri", last_name="Herd"),
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.guest_id, Guest.first_name)
        .into(_MergeOutNT)
    )
    assert sorted((m.merge_action, m.first_name) for m in merged) == [
        ("INSERT", "Zuri"),
        ("UPDATE", "Kofi III"),
    ]

    merged_tbl = await dorm_db.all(
        pg.merge(Guest)
        .using_rows(
            [
                Guest(email="ret2@dorm.pt", first_name="Amina II", last_name="Herd"),
                Guest(email="ret4@dorm.pt", first_name="Boma", last_name="Herd"),
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .when_not_matched_insert(by_name=True)
        .returning(Guest)
        .into(_GuestStrictBM)
    )
    assert sorted(m.full_name for m in merged_tbl) == ["Amina II Herd", "Boma Herd"]

    # DELETE ... RETURNING Table -> .into(BaseModel) (matching row & 0-row)
    deleted = await dorm_db.one(
        pg.delete(Guest).where(Guest.guest_id == g1.guest_id).returning(Guest).into(_GuestStrictBM)
    )
    assert deleted.guest_id == g1.guest_id
    assert (
        await dorm_db.one_or_none(
            pg.delete(Guest)
            .where(Guest.guest_id == g1.guest_id)
            .returning(Guest)
            .into(_GuestStrictBM)
        )
        is None
    )

    # Optimistic-lock table (FrontDeskNote) Returning.into narrows away xmin cleanly.
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="OLK", name="Lock")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="OLK-1",
                name="Lock Dorm",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )

    class _NoteOut(BaseModel):
        model_config = ConfigDict(extra="forbid")

        front_desk_note_id: int
        message: str

    note = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="All clear"))
        .returning(FrontDeskNote)
        .into(_NoteOut)
    )
    assert note.message == "All clear"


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
