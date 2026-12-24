"""Live-PG 18+ parity test for migration APIs across direct and transaction pool modes."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.parametrize("pool_mode", [pgd.enums.PoolMode.DIRECT, pgd.enums.PoolMode.TRANSACTION])
async def test_migration_apis_match_across_pool_modes(
    pg_db: TestDB,
    pool_mode: pgd.enums.PoolMode,
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    pool = await pgd.Pool.connect(
        pg_db.dsn,
        search_path="core",
        max_size=2,
        pool_mode=pool_mode,
    )
    try:
        first_sync = await pgdm.sync_schema(
            pool, (Region, Dormitory), title="init_pool_mode", schema="core"
        )
        assert first_sync is not None
        plan = await pgdm.plan_migration(pool, (Region, Dormitory), schema="core")
        assert plan.ops == ()
        second_sync = await pgdm.sync_schema(
            pool, (Region, Dormitory), title="noop_pool_mode", schema="core"
        )
        assert second_sync is None

        dst_snap = await pgdm.introspect_schema(pool, schema="core")
        assert set(dst_snap.tables) == {"region", "dormitory"}
    finally:
        await pool.close()


async def test_pooler_search_path_quotes_each_schema_separately(pg_db: TestDB) -> None:
    pool = await pgd.Pool.connect(
        pg_db.dsn,
        search_path="core, MySchema",
        max_size=1,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    try:
        assert pgm_catalog.pooler_search_path(pool) == {"search_path": 'core,"MySchema",public'}
    finally:
        await pool.close()

    already_public = await pgd.Pool.connect(
        pg_db.dsn,
        search_path="core, public",
        max_size=1,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    try:
        assert pgm_catalog.pooler_search_path(already_public) == {"search_path": "core,public"}
    finally:
        await already_public.close()

    blank = await pgd.Pool.connect(
        pg_db.dsn,
        search_path="  ,  ",
        max_size=1,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    try:
        assert pgm_catalog.pooler_search_path(blank) == {}
    finally:
        await blank.close()
