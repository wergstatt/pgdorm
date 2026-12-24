"""A pool that has seen the current `_pgdorm` layout stamp skips the bootstrap and existence probes.

Runs on an isolated `template0` database created over native wire: these tests drop and tamper
with `_pgdorm`.
"""

import uuid
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm.runtime import ReadPool
from pgdorm.testing import PgContainerInfo
from tests.test_support.dorm import Region
from tests.test_support.fixtures import worker_db_dsn

pytestmark = pytest.mark.integration


def _stamp_table() -> type[pgd.Table]:
    """`_pgdorm.ledger_layout`, the single-row ledger layout stamp (internal, so found by name)."""
    for tbl in pgm_exec.PGDORM_LEDGER_TABLES:
        if issubclass(tbl, pgd.Table) and tbl.__pg_table__ == "ledger_layout":
            return tbl
    raise LookupError("ledger_layout")


@pytest.fixture
async def private_dsn(pg_info: PgContainerInfo, admin_pool: pgd.Pool) -> AsyncIterator[str]:
    db_name = f"ledger_{uuid.uuid4().hex[:12]}"
    await admin_pool.create_database(db_name, template="template0")
    try:
        yield worker_db_dsn(pg_info, db_name)
    finally:
        await admin_pool.drop_database(db_name, if_exists=True, force=True)


@pytest.fixture
async def pool(private_dsn: str, pg_info: PgContainerInfo) -> AsyncIterator[pgd.Pool]:
    async with await pgd.Pool.connect(private_dsn, pool_mode=pg_info.pool_mode) as p:
        yield p


async def _fresh_pool(dsn: str, pg_info: PgContainerInfo) -> pgd.Pool:
    return await pgd.Pool.connect(dsn, pool_mode=pg_info.pool_mode)


async def test_a_pool_bootstraps_once_then_reads_the_ledger_without_probes(
    pool: pgd.Pool, private_dsn: str, pg_info: PgContainerInfo
) -> None:
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, if_exists=True, cascade=True)
    await pgdm.ensure_pgdorm_schema(pool)
    async with pool.trace() as warm:
        await pgdm.ensure_pgdorm_schema(pool)
        assert await pgdm.migration_history(pool, schema="public") == []
    assert warm.rtts == 1  # the history SELECT itself

    async with await _fresh_pool(private_dsn, pg_info) as other:
        async with other.trace() as cold:
            await pgdm.ensure_pgdorm_schema(other)
            await pgdm.ensure_pgdorm_schema(other)
        assert cold.rtts == 1  # one stamp read, then remembered


async def test_a_dropped_ledger_reads_as_empty_and_is_rebuilt_on_the_next_write(
    pool: pgd.Pool,
) -> None:
    await pgdm.ensure_pgdorm_schema(pool)
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, cascade=True)
    assert await pgdm.migration_history(pool, schema="public") == []

    await pool.create_schema("core", if_not_exists=True)
    await pgdm.ensure_pgdorm_schema(pool)
    await pool.drop_schema(pgm_catalog.PGDORM_SCHEMA, cascade=True)
    # The cached layout is stale: the first ledger read forgets it, the lease re-bootstraps.
    rec = await pgdm.sync_schema(pool, (Region,), title="init", schema="core")
    assert rec is not None
    history = await pgdm.migration_history(pool, schema="core")
    assert [h.title for h in history] == ["init"]


async def test_a_foreign_layout_stamp_triggers_a_self_migration(
    pool: pgd.Pool, private_dsn: str, pg_info: PgContainerInfo
) -> None:
    await pgdm.ensure_pgdorm_schema(pool)
    stamp = _stamp_table()
    fingerprint = stamp.__pg_columns__["fingerprint"]
    foreign = uuid4()
    await pool.execute(
        pgd.update(stamp).set(fingerprint=foreign).allow_full_table(reason="single-row stamp")
    )
    async with await _fresh_pool(private_dsn, pg_info) as other:
        async with other.trace() as tr:
            await pgdm.ensure_pgdorm_schema(other)
        assert tr.rtts > 1  # stamp read, then the locked introspection path
    stamps = await pool.all(pgd.select(stamp).columns(fingerprint))
    assert len(stamps) == 1
    assert stamps[0][0] != foreign


async def test_a_foreign_layout_stamp_still_answers_ledger_history_queries(
    pool: pgd.Pool, private_dsn: str, pg_info: PgContainerInfo
) -> None:
    await pool.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pool, (Region,), title="init_region", schema="core")
    stamp = _stamp_table()
    await pool.execute(
        pgd.update(stamp)
        .set(fingerprint=uuid4())
        .allow_full_table(reason="simulate foreign ledger layout stamp")
    )
    async with await _fresh_pool(private_dsn, pg_info) as other:
        history = await pgdm.migration_history(other, schema="core")
        assert [h.title for h in history] == ["init_region"]


async def test_ledger_readers_accept_read_pool(
    pool: pgd.Pool, private_dsn: str, pg_info: PgContainerInfo
) -> None:
    await pool.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pool, (Region,), title="init_region", schema="core")
    async with await ReadPool.connect(private_dsn, pool_mode=pg_info.pool_mode) as reader:
        history = await pgdm.migration_history(reader, schema="core")
        assert [h.title for h in history] == ["init_region"]
        steps = await pgdm.migration_steps(reader, schema="core")
        assert steps
        events = await pgdm.migration_events(reader, schema="core")
        assert events
        assert await pgm_exec.adopted_history(reader, schema="core") == []
        latest = await pgm_exec.latest_applied(reader, target_schema="core")
        assert latest is not None
        assert latest.title == "init_region"
        dry = await pgm_exec.plan_upgrade(reader, (), schema="core", tables=(Region,))
        assert dry.is_empty
