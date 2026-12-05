"""Required extensions (`btree_gist` for scalar WITHOUT OVERLAPS keys) on a stock database.

The shared test database pre-installs `btree_gist`, so these tests start their own stock
PostgreSQL container: only there does a missing extension surface.
"""

from collections.abc import AsyncIterator, Iterator

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import PG18_IMAGE, postgres_container
from tests.test_support.dorm import (
    Dormitory,
    Rate,
    Region,
    RoomCategoryType,
)

pytestmark = pytest.mark.integration

_EXT_TABLES: tuple[pg.AnyTable, ...] = (
    Region,
    Dormitory,
    RoomCategoryType,
    Rate,
)


@pytest.fixture(scope="module")
def fresh_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as ctr:
        yield ctr.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")


@pytest.fixture
async def fresh_pool(fresh_dsn: str, request: pytest.FixtureRequest) -> AsyncIterator[pg.Pool]:
    schema = f"ext_{request.node.name[-20:].lower()}"
    async with await pg.Pool.connect(fresh_dsn, search_path=schema) as pool:
        await pool.drop_schema(schema, cascade=True)
        await pool.create_schema(schema)
        yield pool


async def _installed(pool: pg.Pool) -> set[str]:
    rows = await pool.all(pg.select(pgm_catalog.PgExtension))
    return {r.extname for r in rows}


async def test_sync_plans_extension_first_and_drift_tracks_it(fresh_pool: pg.Pool) -> None:
    tables = _EXT_TABLES
    await pgm.ensure_pgdorm_schema(fresh_pool)
    assert "btree_gist" not in await _installed(fresh_pool)
    plan = await pgm.plan_migration(fresh_pool, tables)
    ext_idx = next(i for i, op in enumerate(plan.ops) if op.op_kind == "create_extension")
    tbl_idx = next(i for i, op in enumerate(plan.ops) if op.op_kind == "create_table")
    assert ext_idx < tbl_idx
    rec = await pgm.sync_schema(fresh_pool, tables, title="init")
    assert rec is not None
    assert (await pgm.plan_migration(fresh_pool, tables)).is_empty
    assert (await pgm.check_drift(fresh_pool, tables=tables)).in_sync
    assert "btree_gist" in await _installed(fresh_pool)


async def test_create_all_installs_btree_gist_before_the_temporal_table(
    fresh_pool: pg.Pool,
) -> None:
    executed = await fresh_pool.create_all(*_EXT_TABLES)
    assert executed[0] == "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    assert "btree_gist" in await _installed(fresh_pool)
    # Idempotent: a second schema in the same database reuses the installed extension.
    assert (await fresh_pool.create_all(*_EXT_TABLES))[0].startswith("CREATE EXTENSION")
