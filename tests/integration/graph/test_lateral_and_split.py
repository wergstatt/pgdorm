from dataclasses import dataclass
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    Dormitory,
    GuestReview,
    GuestReviewTag,
    Room,
)
from tests.test_support.factories import DormSeededEnv, seed_lisbon


@dataclass(frozen=True, kw_only=True, slots=True)
class RoomBrief:
    room_id: int
    number: str


@dataclass(frozen=True, kw_only=True, slots=True)
class BookingBrief:
    booking_id: int
    reference_code: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DormWithChildren:
    dormitory_id: int
    code: str
    rooms: list[RoomBrief]
    bookings: list[BookingBrief]


@dataclass(frozen=True, kw_only=True, slots=True)
class DormWithFloor1:
    dormitory_id: int
    code: str
    floor1: list[RoomBrief]


@dataclass(frozen=True, kw_only=True, slots=True)
class TagBrief:
    tag: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewWithTags:
    guest_review_id: int
    title: str
    tags: list[TagBrief]


async def test_include_single_rtt_empty_and_explain_helpers(
    dorm_seeded: DormSeededEnv,
    dorm_db: TestDB,
) -> None:
    lis, _opo, _mad = dorm_seeded.seed.dormitories

    async with dorm_seeded.pool.trace() as tr_inc:
        loaded = await dorm_seeded.pool.all(
            pgd.select(Dormitory)
            .include(pgd.include(Room, alias="rooms", order_by=(Room.number.asc(),)))
            .include(pgd.include(Booking, alias="bookings", order_by=(Booking.booking_id.asc(),)))
            .where(Dormitory.code.in_any(["LIS", "OPO"]))
            .order_by(Dormitory.dormitory_id.asc())
            .into(DormWithChildren)
            .tag("graph.include_dorms")
        )
    assert tr_inc.rtts == 1
    assert [d.code for d in loaded] == ["LIS", "OPO"]
    assert len(loaded[0].rooms) == 8
    assert [b.reference_code for b in loaded[1].bookings] == ["DORM-OPO-001"]

    # Filtered child include + empty-parent result
    f_loaded = await dorm_seeded.pool.all(
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="floor1", where=Room.floor == 1))
        .where(Dormitory.dormitory_id == lis.dormitory_id)
        .into(DormWithFloor1)
    )
    assert len(f_loaded[0].floor1) == 4

    empty = await dorm_seeded.pool.all(
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms"))
        .include(pgd.include(Booking, alias="bookings"))
        .where(Dormitory.code == "NONE")
        .into(DormWithChildren)
    )
    assert empty == []

    # QueryTrace.format_report() + ExplainPlan error / backward-scan / Delete structure checks
    async with dorm_seeded.pool.trace() as tr_rep:
        await dorm_seeded.pool.all(pgd.select(Dormitory).order_by(Dormitory.dormitory_id.desc()))
    report_txt = tr_rep.format_report()
    assert "pgdorm Trace" in report_txt
    assert "Flush 1" in report_txt

    plan_desc = await dorm_seeded.pool.explain(
        pgd.select(Dormitory).order_by(Dormitory.dormitory_id.desc()),
        pgd.ExplainOptions(disable_seqscan=True),
    )
    assert plan_desc.total_cost >= 0.0
    assert len(plan_desc.node_types) >= 1
    assert "Backward" in plan_desc.format_structure()
    with pytest.raises(AssertionError, match="Expected index"):
        plan_desc.assert_uses_index("nonexistent_idx_xyz")

    plan_seq = await dorm_seeded.pool.explain(
        pgd.select(Dormitory), pgd.ExplainOptions(disable_seqscan=False)
    )
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        plan_seq.assert_no_seq_scan()

    # Relational 1:N GuestReview + GuestReviewTag loaded in 1 RTT + Delete plan structure
    _seeded_dorm, _seeded_rooms, guests = await seed_lisbon(dorm_db)
    review = await dorm_db.one(
        pgd.insert(GuestReview)
        .values(
            GuestReview(
                guest_id=guests[0].guest_id,
                title="Mud Spa Review",
                body="Warm mud bath",
                score=Decimal("95.00"),
            )
        )
        .returning(GuestReview)
    )
    await dorm_db.execute(
        pgd.insert_many(
            GuestReviewTag,
            [
                GuestReviewTag(guest_review_id=review.guest_review_id, tag="spa"),
                GuestReviewTag(guest_review_id=review.guest_review_id, tag="mud"),
            ],
        )
    )
    async with dorm_db.trace() as tr_tags:
        tagged = await dorm_db.all(
            pgd.select(GuestReview)
            .include(
                pgd.include(GuestReviewTag, alias="tags", order_by=(GuestReviewTag.tag.asc(),))
            )
            .where(GuestReview.guest_review_id == review.guest_review_id)
            .into(ReviewWithTags)
        )
    assert tr_tags.rtts == 1
    assert [t.tag for t in tagged[0].tags] == ["mud", "spa"]

    plan_del = await dorm_db.explain(
        pgd.delete(Dormitory).where(Dormitory.dormitory_id == -999),
        pgd.ExplainOptions(disable_seqscan=True),
    )
    assert "(Delete)" in plan_del.format_structure()
