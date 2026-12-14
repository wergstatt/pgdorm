"""Live-PG 18+ parity test for migration APIs across direct and transaction pool modes."""

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.parametrize("pool_mode", [pg.enums.PoolMode.DIRECT, pg.enums.PoolMode.TRANSACTION])
async def test_migration_apis_match_across_pool_modes(
    pg_db: TestDB,
    pool_mode: pg.enums.PoolMode,
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    pool = await pg.Pool.connect(
        pg_db.dsn,
        search_path="core",
        max_size=2,
        pool_mode=pool_mode,
    )
    try:
        first_sync = await pgm.sync_schema(
            pool, (Region, Dormitory), title="init_pool_mode", schema="core"
        )
        assert first_sync is not None
        plan = await pgm.plan_migration(pool, (Region, Dormitory), schema="core")
        assert plan.ops == ()
        second_sync = await pgm.sync_schema(
            pool, (Region, Dormitory), title="noop_pool_mode", schema="core"
        )
        assert second_sync is None

        dst_snap = await pgm.introspect_schema(pool, schema="core")
        assert set(dst_snap.tables) == {"region", "dormitory"}
    finally:
        await pool.close()
