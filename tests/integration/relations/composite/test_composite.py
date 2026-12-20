from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    Guest,
    GuestReviewArchive,
    RatePlan,
    StayQuote,
)
from tests.test_support.factories import seed_full_dorm


async def _plan_and_quote(dorm_db: TestDB) -> tuple[RatePlan, StayQuote]:
    seed = await seed_full_dorm(dorm_db)
    lisbon = seed.dormitories[0]
    plan = await dorm_db.one(
        pg.insert(RatePlan)
        .values(RatePlan(dormitory_id=lisbon.dormitory_id, name="Lisbon Summer"))
        .returning(RatePlan)
    )
    quote = await dorm_db.one(
        pg.insert(StayQuote)
        .values(
            StayQuote(
                dormitory_id=lisbon.dormitory_id,
                guest_id=seed.guests[0].guest_id,
                rate_plan_id=plan.rate_plan_id,
                nightly_price=Decimal("240.00"),
            )
        )
        .returning(StayQuote)
    )
    return plan, quote


async def test_pg15_composite_fk_set_null_column_list(dorm_db: TestDB) -> None:
    plan, quote = await _plan_and_quote(dorm_db)
    assert quote.rate_plan_id == plan.rate_plan_id

    # Retiring the plan triggers PG 15 `ON DELETE SET NULL (rate_plan_id)`:
    # `dormitory_id` stays NOT NULL while ONLY `rate_plan_id` becomes NULL!
    await dorm_db.execute(pg.delete(RatePlan).where(RatePlan.rate_plan_id == plan.rate_plan_id))
    after = await dorm_db.one(
        pg.select(StayQuote).where(StayQuote.stay_quote_id == quote.stay_quote_id)
    )
    assert after.dormitory_id == quote.dormitory_id
    assert after.rate_plan_id is None

    # The composite key keeps tenants apart: Porto cannot cite a Lisbon plan.
    lisbon_autumn = await dorm_db.one(
        pg.insert(RatePlan)
        .values(RatePlan(dormitory_id=quote.dormitory_id, name="Lisbon Autumn"))
        .returning(RatePlan)
    )
    porto = await dorm_db.one(pg.select(Booking).where(Booking.dormitory_id != quote.dormitory_id))
    with pytest.raises(pg.ForeignKeyViolationError):
        await dorm_db.execute(
            pg.insert(StayQuote).values(
                StayQuote(
                    dormitory_id=porto.dormitory_id,
                    guest_id=quote.guest_id,
                    rate_plan_id=lisbon_autumn.rate_plan_id,
                    nightly_price=Decimal("180.00"),
                )
            )
        )


async def test_using_joins_and_join_lint(dorm_db: TestDB) -> None:
    plan, _quote = await _plan_and_quote(dorm_db)

    # Symmetric composite FK -> emits `JOIN stay_quote USING (dormitory_id, rate_plan_id)`!
    q_using = (
        pg.select(RatePlan)
        .join(StayQuote, require_using=True)
        .columns(RatePlan.name, StayQuote.nightly_price)
        .where(RatePlan.rate_plan_id == plan.rate_plan_id)
        .tag("composite.plan_quotes_using")
    )
    assert await dorm_db.all(q_using) == [("Lisbon Summer", Decimal("240.00"))]
    assert "USING (dormitory_id, rate_plan_id)" in dorm_db._compile(q_using).sql
    plan_using = await dorm_db.explain(q_using, pg.ExplainOptions(disable_seqscan=True))
    plan_using.assert_no_seq_scan()

    # Role-named asymmetric FK (`primary_guest_id` -> `guest_id`):
    # `require_using=True` fails loudly via JoinLintError; default emits clean `JOIN ... ON`.
    with pytest.raises(pg.JoinLintError, match="require_using=True"):
        pg.select(Booking).join(Guest, kind=pg.enums.JoinKind.LEFT, require_using=True)

    q_on = (
        pg.select(Booking)
        .join(Guest, kind=pg.enums.JoinKind.LEFT)
        .columns(Booking.reference_code, Guest.first_name)
        .order_by(Booking.booking_id.asc())
        .tag("composite.bookings_with_lead_guest")
    )
    leads = await dorm_db.all(q_on)
    assert [name for _, name in leads] == ["Jumbo", "Bram", "Ada"]
    plan_on = await dorm_db.explain(q_on, pg.ExplainOptions(disable_seqscan=True))
    plan_on.assert_no_seq_scan()

    # Unindexed FK (guest_review_archive -> guest): blocked by JoinLint until acknowledged!
    lead_guest = await dorm_db.one(pg.select(Guest).where(Guest.first_name == "Jumbo"))
    await dorm_db.insert(
        GuestReviewArchive(
            guest_id=lead_guest.guest_id,
            title="Spacious reinforced floor",
            score=Decimal("4.9"),
        )
    )
    q_unindexed = (
        pg.select(Guest)
        .join(GuestReviewArchive)
        .columns(Guest.first_name, GuestReviewArchive.title)
    )
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        await dorm_db.all(q_unindexed)
    archived = await dorm_db.all(q_unindexed.allow_seq_scan(reason="tiny archive table"))
    assert archived == [("Jumbo", "Spacious reinforced floor")]
