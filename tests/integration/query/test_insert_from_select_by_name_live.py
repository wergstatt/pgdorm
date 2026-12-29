"""Live PostgreSQL tests for `Insert.from_select()` name-matched column resolution."""

from decimal import Decimal

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Guest,
    GuestReview,
    GuestReviewArchive,
    LoyaltyTierType,
    SpeciesType,
    StageGuestFeed,
)


async def test_insert_from_select_matches_columns_by_name_live(pg_db: TestDB) -> None:
    """Selecting columns in any order lands in the matching target columns by name."""
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview, GuestReviewArchive)
    g = await pg_db.one(
        pgd.insert(Guest(email="ada@dorm.pt", first_name="Ada", last_name="Lovelace")).returning(
            Guest
        )
    )
    await pg_db.execute(
        pgd.insert(
            GuestReview(
                guest_id=g.guest_id,
                title="Great mud bath",
                body="Warm and cozy",
                score=Decimal("4.8"),
            )
        )
    )

    # 1. Columns selected in reverse order of GuestReviewArchive declaration still match by name
    await pg_db.execute(
        pgd.insert(GuestReviewArchive).from_select(
            pgd.select(GuestReview).columns(
                GuestReview.score, GuestReview.title, GuestReview.guest_id
            )
        )
    )
    archived = await pg_db.one(pgd.select(GuestReviewArchive))
    assert archived.guest_id == g.guest_id
    assert archived.title == "Great mud bath"
    assert archived.score == Decimal("4.8")

    # 2. CTE and SetOp sources match by name and preserve explicit PKs
    async with pg_db.transaction() as tx:
        await tx.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="grace@dorm.pt",
                    first_name="Grace",
                    last_name="Hopper",
                    species_type_id=g.species_type_id,
                )
            ],
        )
        c = pgd.cte(
            "feed_src",
            pgd.select(StageGuestFeed).columns(
                StageGuestFeed.last_name,
                StageGuestFeed.first_name,
                StageGuestFeed.email,
            ),
        )
        await tx.execute(
            pgd.insert(Guest).from_select(
                pgd.with_(
                    c,
                    query=pgd.select(c).columns(
                        c[StageGuestFeed.last_name],
                        c[StageGuestFeed.first_name],
                        c[StageGuestFeed.email],
                    ),
                )
            )
        )
        hopper = await tx.one(pgd.select(Guest).where(Guest.email == "grace@dorm.pt"))
        assert hopper.first_name == "Grace"
        assert hopper.last_name == "Hopper"

        # 3. SetOp (UNION ALL) with aliased columns in reordered sequence
        u_src = pgd.union_all(
            pgd.select(Guest)
            .where(Guest.email == "ada@dorm.pt")
            .columns(
                Guest.last_name.alias("last_name"),
                Guest.first_name.alias("first_name"),
                pgd.lit("ada2@dorm.pt").alias("email"),
            ),
            pgd.select(Guest)
            .where(Guest.email == "grace@dorm.pt")
            .columns(
                Guest.last_name.alias("last_name"),
                Guest.first_name.alias("first_name"),
                pgd.lit("grace2@dorm.pt").alias("email"),
            ),
        )
        inserted = await tx.all(pgd.insert(Guest).from_select(u_src).returning(Guest))
        by_email = {row.email: (row.first_name, row.last_name) for row in inserted}
        assert by_email == {
            "ada2@dorm.pt": ("Ada", "Lovelace"),
            "grace2@dorm.pt": ("Grace", "Hopper"),
        }
