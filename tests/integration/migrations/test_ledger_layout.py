"""A pool that has seen the current `_pgdm` layout stamp skips the bootstrap and existence probes.

Runs on an isolated `template0` database created over native wire: these tests drop and tamper
with `_pgdm`.
"""

import uuid
from collections.abc import AsyncIterator
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql as psql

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
    """`_pgdm.ledger_layout`, the single-row ledger layout stamp (internal, so found by name)."""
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
        latest = await pgm_exec.latest_applied(reader, target_schema="core")
        assert latest is not None
        assert latest.title == "init_region"
        dry = await pgm_exec.plan_upgrade(reader, (), schema="core", tables=(Region,))
        assert dry.is_empty


@pytest.mark.parametrize("with_legacy_rows", [False, True])
async def test_upgrade_from_v4_ledger_preserves_legacy_migration_record_table_and_rows(
    pool: pgd.Pool,
    private_dsn: str,
    pg_info: PgContainerInfo,
    *,
    with_legacy_rows: bool,
) -> None:
    """Upgrading from a v4 ledger bumps `_pgdm.ledger_layout` to v5 without touching user data."""
    await pool.create_schema("core", if_not_exists=True)
    rec = await pgdm.sync_schema(pool, (Region,), title="v4_initial", schema="core")
    assert rec is not None

    legacy_v4_fp = uuid4()
    async with await psycopg.AsyncConnection.connect(
        private_dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        await conn.execute(
            "CREATE TABLE _pgdm.legacy_migration_record ("
            "legacy_migration_record_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, "
            "migration_record_id BIGINT NOT NULL "
            "REFERENCES _pgdm.migration_record(migration_record_id) ON DELETE CASCADE, "
            "target_schema TEXT NOT NULL, "
            "source TEXT NOT NULL, "
            "legacy_id TEXT NOT NULL, "
            "parent_ids TEXT, "
            "title TEXT NOT NULL DEFAULT '', "
            "source_file TEXT NOT NULL DEFAULT '', "
            "applied_at TIMESTAMPTZ, "
            "imported_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        if with_legacy_rows:
            await conn.execute(
                "INSERT INTO _pgdm.legacy_migration_record "
                "(migration_record_id, target_schema, source, legacy_id, parent_ids, title) "
                "VALUES "
                "(%s, 'core', 'alembic', 'rev_0001', NULL, 'initial'), "
                "(%s, 'core', 'alembic', 'rev_0002', 'rev_0001', 'add_regions')",
                (rec.migration_record_id, rec.migration_record_id),
            )
        await conn.execute("ALTER TABLE _pgdm.migration_record DROP COLUMN IF EXISTS managed_roles")
        await conn.execute("ALTER TABLE _pgdm.migration_record DROP COLUMN IF EXISTS backend_start")
        await conn.execute(
            "UPDATE _pgdm.ledger_layout "
            "SET layout_version = 4, fingerprint = %s "
            "WHERE ledger_layout_id = 1",
            (legacy_v4_fp,),
        )

    # Fresh pool sees the v4 stamp, self-migrates to v7, and leaves legacy rows intact.
    async with await _fresh_pool(private_dsn, pg_info) as upgraded:
        await pgdm.ensure_pgdorm_schema(upgraded)
        history = await pgdm.migration_history(upgraded, schema="core")
        assert [h.title for h in history] == ["v4_initial"]

        stamp = _stamp_table()
        ver, fp = await upgraded.one(
            pgd.select(stamp).columns(
                stamp.__pg_columns__["layout_version"],
                stamp.__pg_columns__["fingerprint"],
            )
        )
        assert ver == 8
        assert fp != legacy_v4_fp

    async with await psycopg.AsyncConnection.connect(
        private_dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        cur = await conn.execute(
            "SELECT source, legacy_id, title "
            "FROM _pgdm.legacy_migration_record "
            "ORDER BY legacy_migration_record_id"
        )
        rows = await cur.fetchall()
        expected = (
            [("alembic", "rev_0001", "initial"), ("alembic", "rev_0002", "add_regions")]
            if with_legacy_rows
            else []
        )
        assert rows == expected


async def test_upgrade_from_v5_ledger_without_managed_roles_column_requires_no_manual_steps(
    pool: pgd.Pool,
    private_dsn: str,
    pg_info: PgContainerInfo,
) -> None:
    """Read-only commands tolerate an outdated v5 ledger without running DDL; writes upgrade it."""
    await pool.create_schema("core", if_not_exists=True)
    rec = await pgdm.sync_schema(pool, (Region,), title="v5_initial", schema="core")
    assert rec is not None

    legacy_v5_fp = uuid4()
    ro_user = f"ledger_ro_{uuid4().hex[:8]}"
    async with await psycopg.AsyncConnection.connect(
        private_dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        await conn.execute(
            "INSERT INTO _pgdm.migration_record "
            "(target_schema, version, title, checksum, "
            " migration_mode_type_id, migration_status_type_id, started_at) "
            "VALUES ('other_schema', '20260101_000000', 'other', %s, 1, 2, now()), "
            "       ('core', '20260101_000001', 'failed_row', %s, 1, 3, now())",
            (uuid4(), uuid4()),
        )
        await conn.execute("ALTER TABLE _pgdm.migration_record DROP COLUMN managed_roles")
        await conn.execute("ALTER TABLE _pgdm.migration_record DROP COLUMN backend_start")
        await conn.execute(
            "UPDATE _pgdm.ledger_layout "
            "SET layout_version = 5, fingerprint = %s "
            "WHERE ledger_layout_id = 1",
            (legacy_v5_fp,),
        )
        ro_ident = psql.Identifier(ro_user)
        await conn.execute(psql.SQL("CREATE ROLE {} LOGIN PASSWORD 'ro_pw'").format(ro_ident))
        await conn.execute(psql.SQL("GRANT USAGE ON SCHEMA _pgdm, core TO {}").format(ro_ident))
        await conn.execute(
            psql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA _pgdm, core TO {}").format(ro_ident)
        )

    ro_dsn = private_dsn.replace("://postgres@", f"://{ro_user}:ro_pw@")
    if ro_dsn == private_dsn:
        head, tail = private_dsn.split("://", 1)
        _, host_part = tail.split("@", 1)
        ro_dsn = f"{head}://{ro_user}:ro_pw@{host_part}"

    try:
        # 1. ReadPool reads history, drift, and plan_upgrade without error or DDL.
        async with await ReadPool.connect(private_dsn, pool_mode=pg_info.pool_mode) as reader:
            history = await pgdm.migration_history(reader, schema="core")
            assert [h.title for h in history] == ["v5_initial", "failed_row"]
            assert history[0].managed_roles is None
            assert history[0].backend_start is None
            assert (await pgdm.check_drift(reader, tables=(Region,), schema="core")).in_sync
            assert (await pgdm.plan_upgrade(reader, (), schema="core", tables=(Region,))).is_empty

        # 2. A limited PostgreSQL role (USAGE + SELECT only) runs drift, plan, history, status.
        async with await pgd.Pool.connect(ro_dsn, pool_mode=pg_info.pool_mode) as limited:
            assert (await pgdm.check_drift(limited, tables=(Region,), schema="core")).in_sync
            assert [h.title for h in await pgdm.migration_history(limited, schema="core")] == [
                "v5_initial",
                "failed_row",
            ]
            latest = await pgm_exec.latest_applied(limited, schema="core")
            assert latest is not None
            assert latest.managed_roles is None
            assert (await pgdm.plan_migration(limited, (Region,), schema="core")).is_empty
            ro_drift = await pgdm.check_drift(limited.read_only(), tables=(Region,), schema="core")
            assert ro_drift.in_sync

        # 3. Read-only commands with an owner Pool ALSO leave the v5 ledger layout untouched.
        async with await _fresh_pool(private_dsn, pg_info) as fresh:
            assert (await pgdm.check_drift(fresh, tables=(Region,), schema="core")).in_sync
            assert (await pgdm.plan_migration(fresh, (Region,), schema="core")).is_empty
            stamp = _stamp_table()
            ver = await fresh.scalar(
                pgd.select(stamp).columns(stamp.__pg_columns__["layout_version"])
            )
            assert ver == 5

            # 4. A write command (sync_schema) hitting 42703 self-migrates `_pgdm` to v8.
            await pgdm.sync_schema(fresh, (Region,), schema="core")
            ver_after = await fresh.scalar(
                pgd.select(stamp).columns(stamp.__pg_columns__["layout_version"])
            )
            assert ver_after == 8
    finally:
        async with await psycopg.AsyncConnection.connect(
            private_dsn, autocommit=True, prepare_threshold=None
        ) as conn:
            ro_ident = psql.Identifier(ro_user)
            await conn.execute(
                psql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA _pgdm, core FROM {}").format(ro_ident)
            )
            await conn.execute(
                psql.SQL("REVOKE ALL ON SCHEMA _pgdm, core FROM {}").format(ro_ident)
            )
            await conn.execute(psql.SQL("DROP ROLE IF EXISTS {}").format(ro_ident))
