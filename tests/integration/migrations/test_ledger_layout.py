"""A pool that has seen the current `_pgdorm` layout stamp skips the bootstrap and existence probes.

Runs on a private PostgreSQL container: these tests drop and tamper with the shared `_pgdorm`.
"""

from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm.testing import PG18_IMAGE, postgres_container
from tests.integration.migrations.schema import Account

pytestmark = pytest.mark.integration


def _stamp_table() -> type[pg.Table]:
    """`_pgdorm.ledger_layout`, the single-row ledger layout stamp (internal, so found by name)."""
    for tbl in pgm_exec.PGDORM_LEDGER_TABLES:
        if issubclass(tbl, pg.Table) and tbl.__pg_table__ == "ledger_layout":
            return tbl
    raise LookupError("ledger_layout")


@pytest.fixture(scope="module")
def private_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as ctr:
        yield ctr.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")


@pytest.fixture
async def pool(private_dsn: str) -> AsyncIterator[pg.Pool]:
    async with await pg.Pool.connect(private_dsn) as p:
        yield p


async def _fresh_pool(dsn: str) -> pg.Pool:
    return await pg.Pool.connect(dsn)


async def test_a_pool_bootstraps_once_then_reads_the_ledger_without_probes(
    pool: pg.Pool, private_dsn: str
) -> None:
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, if_exists=True, cascade=True)
    await pgm.ensure_pgdorm_schema(pool)
    async with pool.trace() as warm:
        await pgm.ensure_pgdorm_schema(pool)
        assert await pgm.migration_history(pool, schema="public") == []
    assert warm.rtts == 1  # the history SELECT itself

    async with await _fresh_pool(private_dsn) as other:
        async with other.trace() as cold:
            await pgm.ensure_pgdorm_schema(other)
            await pgm.ensure_pgdorm_schema(other)
        assert cold.rtts == 1  # one stamp read, then remembered


async def test_a_dropped_ledger_reads_as_empty_and_is_rebuilt_on_the_next_write(
    pool: pg.Pool,
) -> None:
    await pgm.ensure_pgdorm_schema(pool)
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, cascade=True)
    assert await pgm.migration_history(pool, schema="public") == []

    await pool.create_schema("ledger_drop", if_not_exists=True)
    await pgm.ensure_pgdorm_schema(pool)
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, cascade=True)
    # The cached layout is stale: the first ledger read forgets it, the lease re-bootstraps.
    rec = await pgm.sync_schema(pool, (Account,), title="init", schema="ledger_drop")
    assert rec is not None
    history = await pgm.migration_history(pool, schema="ledger_drop")
    assert [h.title for h in history] == ["init"]


async def test_a_foreign_layout_stamp_triggers_a_self_migration(
    pool: pg.Pool, private_dsn: str
) -> None:
    await pgm.ensure_pgdorm_schema(pool)
    stamp = _stamp_table()
    fingerprint = stamp.__pg_columns__["fingerprint"]
    foreign = uuid4()
    await pool.execute(
        pg.update(stamp).set(fingerprint=foreign).allow_full_table(reason="single-row stamp")
    )
    async with await _fresh_pool(private_dsn) as other:
        async with other.trace() as tr:
            await pgm.ensure_pgdorm_schema(other)
        assert tr.rtts > 1  # stamp read, then the locked introspection path
    stamps = await pool.all(pg.select(stamp).columns(fingerprint))
    assert len(stamps) == 1
    assert stamps[0][0] != foreign
