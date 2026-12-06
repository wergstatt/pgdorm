from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple, assert_type

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    Charge,
    ChargeKind,
    Dormitory,
    Guest,
    GuestReview,
    LoyaltyTier,
    Region,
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
