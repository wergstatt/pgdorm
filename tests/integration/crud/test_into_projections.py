from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple, assert_type

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import TestDB, build, create
from tests.test_support.dorm import (
    Booking,
    Charge,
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
    alice = await create(
        dorm_db, Guest, first_name="Alice", loyalty_tier_type_id=LoyaltyTier.MATRIARCH
    )
    bob = await create(dorm_db, Guest, first_name="Bob", loyalty_tier_type_id=LoyaltyTier.CALF)

    # 1. Returning.into(NamedTuple)
    inserted_ref = await dorm_db.one(
        pgd.insert(GuestReview)
        .values(build(GuestReview, guest=alice, title="BOOK-1", score=Decimal("4.5")))
        .returning(GuestReview.guest_review_id, GuestReview.title)
        .into(_InsertedReviewRef)
    )
    assert_type(inserted_ref, _InsertedReviewRef)
    assert inserted_ref.title == "BOOK-1"

    await dorm_db.insert_many(
        [
            build(GuestReview, guest=alice, title="MUG-2", score=Decimal("3.5")),
            build(GuestReview, guest=bob, title="PEN-3", score=Decimal("5.0")),
        ]
    )

    # 2. Single-table auto-projection into @dataclass (emits ONLY declared fields, zero over-fetch!)
    q_cards = pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestCard)
    assert_type(q_cards, pgt.Select[_GuestCard])
    compiled_cards = pgd.compile(q_cards)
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
        pgd.select(GuestReview)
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

    pq_cards = pgd.prepare(
        pgd.select(Guest)
        .where(Guest.loyalty_tier_type_id == pgd.param("tier", LoyaltyTier))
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
        pgd.select(GuestReview)
        .join(Guest, require_using=True)
        .columns(
            Guest.first_name,
            pgd.fn.count(GuestReview.guest_review_id).alias("review_count"),
            pgd.fn.sum(GuestReview.score).alias("total_score"),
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
        pgd.union(
            pgd.select(Guest)
            .columns(Guest.first_name)
            .where(Guest.loyalty_tier_type_id == LoyaltyTier.MATRIARCH),
            pgd.select(Guest)
            .columns(Guest.first_name)
            .where(Guest.loyalty_tier_type_id == LoyaltyTier.CALF),
        )
        .order_by(Guest.first_name.asc())
        .into(_NameOnly)
    )
    assert await ro.all(q_union) == [_NameOnly(first_name="Alice"), _NameOnly(first_name="Bob")]

    c_pro = pgd.cte("c_pro", pgd.select(Guest).columns(Guest.first_name))
    q_with = pgd.with_(
        c_pro,
        query=pgd.select(c_pro)
        .columns(c_pro[Guest.first_name])
        .order_by(c_pro[Guest.first_name].asc()),
    ).into(_NameOnly)
    assert await ro.all(q_with) == [_NameOnly(first_name="Alice"), _NameOnly(first_name="Bob")]

    # 6. Duplicate wire column names raise ValueError from Rust hydrator
    with pytest.raises(ValueError, match="Duplicate column name"):
        await ro.all(pgd.select(Guest).columns(Guest.first_name, Guest.first_name).into(_NameOnly))


def test_into_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _BadFieldDto:
        guest_id: int
        nonexistent_col: str

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pgd.select(Guest).into(Guest)
    with pytest.raises(
        TypeError, match=r"requires a @dataclass, NamedTuple, or Pydantic BaseModel"
    ):
        pgd.select(Guest).into(int)
    with pytest.raises(pgd.errors.QueryBuildError, match="do not exist on Guest"):
        pgd.select(Guest).into(_BadFieldDto)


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
    reg = await create(dorm_db, Region, code="SAV", name="Savanna")
    dorm = await create(dorm_db, Dormitory, use=reg, name="Baobab Hall")
    alice = await create(dorm_db, Guest, first_name="Alice")
    bob = await create(dorm_db, Guest, first_name="Bob")
    stay_paid = await create(dorm_db, Booking, use=(dorm, alice))
    stay_unpaid = await create(dorm_db, Booking, use=(dorm, bob))
    charge = await create(dorm_db, Charge, use=stay_paid, unit_price=Decimal("99.50"))

    q = (
        pgd.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Region)
        .join(Charge, kind=pgd.enums.JoinKind.LEFT)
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
