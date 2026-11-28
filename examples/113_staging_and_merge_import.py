# Ephemeral pg_temp staging (ON COMMIT DROP) fused with PG 18 MERGE ... RETURNING in 1 RTT.

import asyncio

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Guest, LoyaltyTier, Species, StayPreferences

SCHEMA = "ex_staging_and_merge_import"


class GuestFeedStage(pg.Table, name="stage_guest_feed", temp=True, on_commit="drop"):
    email: pg.Col[str] = pg.col()
    first_name: pg.Col[str] = pg.col()
    last_name: pg.Col[str] = pg.col()
    species: pg.Col[Species] = pg.col()
    country: pg.Col[str | None] = pg.col(default=None)
    loyalty_tier: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: pg.Col[int] = pg.col(default=0)
    preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: pg.Col[bool] = pg.col(default=False)


async def merge_nightly_ota_feed(pool: pg.Pool) -> None:
    # Nightly travel-agency feed: update existing guests' surname/country, insert newcomers,
    # and report exact INSERT/UPDATE actions plus OLD -> NEW deltas via PG 18 MERGE RETURNING.
    merge_stmt = (
        pg.merge(Guest)
        .using(GuestFeedStage)
        .on(Guest.email)
        .when_matched_update(
            last_name=GuestFeedStage.last_name,
            country=GuestFeedStage.country,
        )
        .when_not_matched_insert(
            email=GuestFeedStage.email,
            first_name=GuestFeedStage.first_name,
            last_name=GuestFeedStage.last_name,
            species=GuestFeedStage.species,
            country=GuestFeedStage.country,
            loyalty_tier=GuestFeedStage.loyalty_tier,
            peanut_points=GuestFeedStage.peanut_points,
            preferences=GuestFeedStage.preferences,
            marketing_opt_in=GuestFeedStage.marketing_opt_in,
        )
        .returning(
            pg.merge_action(),
            Guest.email,
            pg.old(Guest.last_name),
            pg.new(Guest.last_name),
        )
        .tag("examples.merge_ota_guests")
    )

    feed_rows = [
        GuestFeedStage(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari-Okavango",
            species=Species.SAVANNA,
            country="BW",
        ),
        GuestFeedStage(
            email="zuri@serengeti.org",
            first_name="Zuri",
            last_name="Serengeti",
            species=Species.SAVANNA,
            country="TZ",
        ),
    ]

    # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP, PgBouncer-safe!) + UNNEST + INDEX + ANALYZE +
    # MERGE ... RETURNING + COMMIT all execute in ONE single round trip!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            GuestFeedStage,
            feed_rows,
            index_on=(GuestFeedStage.email,),
            analyze=True,
        )
        h_deltas = pipe.add(merge_stmt)

    deltas = sorted(h_deltas.all(), key=lambda r: r[1])
    print(f"merged {len(deltas)} feed rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => merged 2 feed rows in 1 RTT (7 stmts):
    for action, email, old_last, new_last in deltas:
        print(f"  {action} {email}: {old_last} -> {new_last}")
        # =>   UPDATE jumbo@savanna.org: Kalahari -> Kalahari-Okavango
        # =>   INSERT zuri@serengeti.org: None -> Serengeti

    (total_guests,) = await pool.one(pg.select(Guest).columns(pg.count()))
    print(f"total guests after merge: {total_guests}")
    # => total guests after merge: 4


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    await seed_lisbon_dorm(pool)
    await merge_nightly_ota_feed(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
