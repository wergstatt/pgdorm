from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB, assert_matches, create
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
    plan = await create(dorm_db, RatePlan, dormitory=lisbon, name="Lisbon Summer")
    quote = await create(
        dorm_db,
        StayQuote,
        guest=seed.guests[0],
        rate_plan=plan,
        nightly_price=Decimal("240.00"),
    )
    return plan, quote


async def test_pg15_composite_fk_set_null_column_list(dorm_db: TestDB) -> None:
    plan, quote = await _plan_and_quote(dorm_db)
    assert quote.rate_plan_id == plan.rate_plan_id

    # Retiring the plan triggers PG 15 `ON DELETE SET NULL (rate_plan_id)`:
    # `dormitory_id` stays NOT NULL while ONLY `rate_plan_id` becomes NULL!
    await dorm_db.execute(pgd.delete(RatePlan).where(RatePlan.rate_plan_id == plan.rate_plan_id))
    after = await dorm_db.one(
        pgd.select(StayQuote).where(StayQuote.stay_quote_id == quote.stay_quote_id)
    )
    assert_matches(after, dormitory_id=quote.dormitory_id, rate_plan_id=None)

    # The composite key keeps tenants apart: Porto cannot cite a Lisbon plan.
    lisbon_autumn = await create(
        dorm_db, RatePlan, dormitory_id=quote.dormitory_id, name="Lisbon Autumn"
    )
    porto = await dorm_db.one(pgd.select(Booking).where(Booking.dormitory_id != quote.dormitory_id))
    with pytest.raises(pgd.errors.ForeignKeyViolationError):
        await dorm_db.insert(
            StayQuote(
                dormitory_id=porto.dormitory_id,
                guest_id=quote.guest_id,
                rate_plan_id=lisbon_autumn.rate_plan_id,
                nightly_price=Decimal("180.00"),
            )
        )


async def test_using_joins_and_join_lint(dorm_db: TestDB) -> None:
    plan, _quote = await _plan_and_quote(dorm_db)

    # Symmetric composite FK -> emits `JOIN stay_quote USING (dormitory_id, rate_plan_id)`!
    q_using = (
        pgd.select(RatePlan)
        .join(StayQuote, require_using=True)
        .columns(RatePlan.name, StayQuote.nightly_price)
        .where(RatePlan.rate_plan_id == plan.rate_plan_id)
        .tag("composite.plan_quotes_using")
    )
    assert await dorm_db.all(q_using) == [("Lisbon Summer", Decimal("240.00"))]
    assert "USING (dormitory_id, rate_plan_id)" in dorm_db._compile(q_using).sql
    plan_using = await dorm_db.explain(q_using, pgd.ExplainOptions(disable_seqscan=True))
    plan_using.assert_no_seq_scan()

    # Role-named asymmetric FK (`primary_guest_id` -> `guest_id`):
    # `require_using=True` fails loudly via JoinLintError; default emits clean `JOIN ... ON`.
    with pytest.raises(pgd.errors.JoinLintError, match="require_using=True"):
        pgd.select(Booking).join(Guest, kind=pgd.enums.JoinKind.LEFT, require_using=True)

    q_on = (
        pgd.select(Booking)
        .join(Guest, kind=pgd.enums.JoinKind.LEFT)
        .columns(Booking.reference_code, Guest.first_name)
        .order_by(Booking.booking_id.asc())
        .tag("composite.bookings_with_lead_guest")
    )
    leads = await dorm_db.all(q_on)
    assert [name for _, name in leads] == ["Jumbo", "Bram", "Ada"]
    plan_on = await dorm_db.explain(q_on, pgd.ExplainOptions(disable_seqscan=True))
    plan_on.assert_no_seq_scan()

    # Unindexed FK (guest_review_archive -> guest): blocked by JoinLint until acknowledged!
    lead_guest = await dorm_db.one(pgd.select(Guest).where(Guest.first_name == "Jumbo"))
    await create(
        dorm_db,
        GuestReviewArchive,
        guest=lead_guest,
        title="Spacious reinforced floor",
        score=Decimal("4.9"),
    )
    q_unindexed = (
        pgd.select(Guest)
        .join(GuestReviewArchive)
        .columns(Guest.first_name, GuestReviewArchive.title)
    )
    with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
        await dorm_db.all(q_unindexed)
    archived = await dorm_db.all(q_unindexed.allow_seq_scan(reason="tiny archive table"))
    assert archived == [("Jumbo", "Spacious reinforced floor")]
