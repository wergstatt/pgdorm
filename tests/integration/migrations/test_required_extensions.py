"""Required extensions (`btree_gist` for scalar WITHOUT OVERLAPS keys) on a stock database.

The shared test database pre-installs `btree_gist`, so these tests start their own stock
PostgreSQL container: only there does a missing extension surface.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import date

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PG18_IMAGE, postgres_container

pytestmark = pytest.mark.integration


class ExtRoom(pg.Table, schema="public"):
    ext_room_id: pg.Col[int] = pg.pk()


class ExtStay(pg.Table, schema="public"):
    ext_room_id: pg.Col[int] = pg.fk(ExtRoom.ext_room_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.ext_room_id, cls.during),)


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
    rows = await pool.all(pg.select(pgm.PgExtension))
    return {r.extname for r in rows}


async def test_sync_plans_extension_first_and_drift_tracks_it(fresh_pool: pg.Pool) -> None:
    tables = (ExtRoom, ExtStay)
    await pgm.ensure_pgdorm_schema(fresh_pool)
    assert "btree_gist" not in await _installed(fresh_pool)
    plan = await pgm.plan_migration(fresh_pool, tables)
    assert plan.ops[0].op_kind == "create_extension"
    rec = await pgm.sync_schema(fresh_pool, tables, title="init")
    assert rec is not None
    assert (await pgm.plan_migration(fresh_pool, tables)).is_empty
    assert (await pgm.check_drift(fresh_pool, tables=tables)).in_sync
    assert "btree_gist" in await _installed(fresh_pool)


async def test_create_all_installs_btree_gist_before_the_temporal_table(
    fresh_pool: pg.Pool,
) -> None:
    executed = await fresh_pool.create_all(ExtRoom, ExtStay)
    assert executed[0] == "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    assert "btree_gist" in await _installed(fresh_pool)
    # Idempotent: a second schema in the same database reuses the installed extension.
    assert (await fresh_pool.create_all(ExtRoom, ExtStay))[0].startswith("CREATE EXTENSION")
