# Ephemeral pg_temp staging (ON COMMIT DROP) fused with MERGE ... RETURNING in 1 RTT.

import asyncio

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Guest, Species, StageGuestFeed

SCHEMA = "ex_staging_and_merge_import"


async def sync_ota_feed(pool: pgd.Pool, feed_rows: list[StageGuestFeed]) -> None:
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name, country=StageGuestFeed.country)
        .when_not_matched_insert(by_name=True)
        .returning(
            pgd.fn.merge_action(), Guest.email, pgd.old(Guest.last_name), pgd.new(Guest.last_name)
        )
        .tag("examples.merge_ota_guests")
    )

    # BEGIN + CREATE TEMP (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE + MERGE + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            feed_rows,
            pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        h_deltas = pipe.add(merge_stmt)

    deltas = sorted(h_deltas.all(), key=lambda r: r[1])
    print(f"merged {len(deltas)} feed rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => merged 2 feed rows in 1 RTT (7 stmts):
    for action, email, old_last, new_last in deltas:
        print(f"  {action} {email}: {old_last} -> {new_last}")
        # =>   UPDATE jumbo@savanna.org: Kalahari -> Kalahari-Okavango
        # =>   INSERT zuri@serengeti.org: None -> Serengeti


async def merge_nightly_ota_feed(pool: pgd.Pool) -> None:
    # Nightly travel-agency feed: update existing guests' surname/country, insert newcomers,
    # and report exact INSERT/UPDATE actions plus OLD -> NEW deltas via MERGE RETURNING.
    feed_rows = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari-Okavango",
            species_type_id=Species.SAVANNA,
            country="BW",
        ),
        StageGuestFeed(
            email="zuri@serengeti.org",
            first_name="Zuri",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
            country="TZ",
        ),
    ]
    await sync_ota_feed(pool, feed_rows)

    (total_guests,) = await pool.one(pgd.select(Guest).columns(pgd.fn.count()))
    print(f"total guests after merge: {total_guests}")
    # => total guests after merge: 4


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    await seed_lisbon_dorm(pool)


async def run(pool: pgd.Pool) -> None:
    await merge_nightly_ota_feed(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
