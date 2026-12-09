"""Live PostgreSQL tests for `TemplateDatabase`, `isolated_db`, `reset_tables`, and leak checks."""

import contextlib

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TemplateDatabase,
    isolated_db,
    reset_tables,
)
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    Dormitory,
    Guest,
    GuestReviewArchive,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    Species,
    SpeciesType,
)
from tests.test_support.factories import create_dorm_schema, seed_full_dorm

pytestmark = pytest.mark.integration


async def test_template_database_clones_and_reset_tables_1rtt(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external or pg_info.pgbouncer:
        pytest.skip("TemplateDatabase database-clone test requires direct local container")

    setup_calls = 0

    async def _setup(pool: pg.Pool) -> None:
        nonlocal setup_calls
        setup_calls += 1
        await create_dorm_schema(pool)

    async with TemplateDatabase(pg_info.dsn, setup=_setup) as tpl:
        assert tpl.name is not None
        assert setup_calls == 1

        async with tpl.clone() as db1:
            await seed_full_dorm(db1)
            assert len(await db1.all(pg.select(Guest))) == 6

            async with db1.trace() as tr:
                cleared = await reset_tables(
                    db1,
                    *DORM_CORE_TABLES,
                    exclude=(GuestReviewArchive,),
                )
            assert tr.rtts == 1
            assert "guest" in cleared
            assert "region" in cleared
            assert "species_type" not in cleared
            assert "guest_review_archive" not in cleared
            assert await db1.all(pg.select(Guest)) == []
            assert await db1.all(pg.select(Region)) == []
            assert len(await db1.all(pg.select(SpeciesType))) > 0

        # Second clone starts completely clean with setup never re-run.
        async with tpl.clone() as db2:
            assert setup_calls == 1
            assert await db2.all(pg.select(Guest)) == []


async def test_isolated_db_and_teardown_connection_leak_warning(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external or pg_info.pgbouncer:
        pytest.skip("isolated_db test requires direct local container")

    tables = (Region, Dormitory, SpeciesType, LoyaltyTierType, Guest)
    async with isolated_db(pg_info.dsn, tables=tables) as db:
        eu = await db.insert(Region(code="EU", name="Europe"))
        await db.insert(Region(code="PT", name="Portugal", parent_region_id=eu.region_id))
        await db.insert(
            Guest(
                email="leaker@savanna.org",
                first_name="Lulu",
                last_name="Savanna",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.GOLD,
                peanut_points=10,
            )
        )
        assert len(await db.all(pg.select(Region))) == 2
        cleared = await reset_tables(db, *tables)
        assert cleared.index("guest") < cleared.index("region") or "region" in cleared
        assert await db.all(pg.select(Region)) == []
        assert await db.all(pg.select(Guest)) == []

    # Leaving a transaction checked out on exit emits ResourceWarning.
    async def _exit_with_leaked_tx() -> None:
        dangling_tx_cm = None
        try:
            async with isolated_db(pg_info.dsn, tables=(Region,)) as db:
                dangling_tx_cm = db.transaction()
                tx = await dangling_tx_cm.__aenter__()
                await tx.insert(Region(code="AF", name="Africa"))
                assert db.stats().connections_in_use == 1
        finally:
            if dangling_tx_cm is not None:
                with contextlib.suppress(RuntimeError, pg.PostgresError):
                    await dangling_tx_cm.__aexit__(RuntimeError, RuntimeError("teardown"), None)

    with pytest.warns(ResourceWarning, match=r"connection\(s\) still checked out"):
        await _exit_with_leaked_tx()

    # Empty reset_tables returns [] cleanly.
    async with isolated_db(pg_info.dsn, tables=(SpeciesType,)) as db:
        assert await reset_tables(db, SpeciesType) == []
