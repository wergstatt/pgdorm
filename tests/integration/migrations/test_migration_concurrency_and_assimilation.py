import asyncio
import contextlib

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region
from tests.test_support.onboarding import load_sql_schema


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Non-transactional CONCURRENTLY steps ignore LockPolicy lock_timeout and "
        "statement_timeout, hanging past 500ms despite 50ms/100ms policy limits"
    ),
)
async def test_non_transactional_steps_enforce_lock_and_statement_timeouts(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    blocker_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, search_path="core", pool_mode=pg_info.pool_mode
    )
    mig = pgdm.Migration(
        version="20990101_000201",
        title="concurrent_index_under_write_tx",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="idx_region_name_conc", columns=("name",)),
            ),
        ),
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.execute(pgd.insert(Region).values(Region(code="BLK", name="Blocker")))
            with pytest.raises((pgdm.MigrationLockError, pgd.PostgresError)):
                await asyncio.wait_for(
                    pgdm.upgrade_schema(
                        pg_db,
                        [mig],
                        schema="core",
                        policy=pgdm.MigrationPolicy(
                            online=True,
                            lock_policy=pgdm.LockPolicy(
                                lock_timeout="50ms",
                                statement_timeout="100ms",
                                lock_retries=1,
                                lock_retry_delay=0.01,
                            ),
                        ),
                    ),
                    timeout=0.5,
                )
    finally:
        await blocker_pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "After a stale runner loses its expired lease and is marked FAILED, its in-flight "
        "CREATE INDEX CONCURRENTLY still finishes and persists idx_region_name_stale in PG"
    ),
)
async def test_expired_lease_prevents_stale_runner_from_committing_concurrent_ddl(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    blocker_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, search_path="core", pool_mode=pg_info.pool_mode
    )
    mig_a = pgdm.Migration(
        version="20990101_000202",
        title="stale_concurrent_index",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="idx_region_name_stale", columns=("name",)),
            ),
        ),
    )
    mig_b = pgdm.Migration(
        version="20990101_000203",
        title="reclaimed_table",
        ops=(
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="reclaim_marker",
                    schema="core",
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="reclaim_marker_id",
                            pg_type="bigint",
                            primary_key=True,
                            identity=True,
                        ),
                    ),
                )
            ),
        ),
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.execute(pgd.insert(Region).values(Region(code="HOLD", name="Holder")))
            task_a = asyncio.create_task(
                pgdm.upgrade_schema(
                    pg_db,
                    [mig_a],
                    schema="core",
                    policy=pgdm.MigrationPolicy(
                        online=True, lock_policy=pgdm.LockPolicy(lease_seconds=0)
                    ),
                )
            )
            await asyncio.sleep(0.5)
            await pgdm.upgrade_schema(pg_db, [mig_b], schema="core")

        with contextlib.suppress(pgdm.MigrationError, pgd.PostgresError):
            await task_a

        snap = await pgdm.introspect_schema(pg_db, "core")
        assert "idx_region_name_stale" not in [i.name for i in snap.tables["region"].indexes]
    finally:
        await blocker_pool.close()


async def test_multi_schema_migrations_mutually_exclude_overlapping_schemas(
    pg_db: TestDB,
) -> None:
    s1, s2 = "lock_s1", "lock_s2"
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema=s1), pgdm.CreateSchema(schema=s2))

    entered = asyncio.Event()
    proceed = asyncio.Event()
    active = 0
    overlapped = False

    async def hold_work(_tx: pgd.Transaction) -> None:
        nonlocal active, overlapped
        active += 1
        if active > 1:
            overlapped = True
        entered.set()
        await proceed.wait()
        active -= 1

    async def contending_work(_tx: pgd.Transaction) -> None:
        nonlocal active, overlapped
        active += 1
        if active > 1:
            overlapped = True
        active -= 1

    mig1 = pgdm.Migration(
        version="20990101_000204",
        title="multi_a",
        ops=(pgdm.RunPython(name="work_a", fn=hold_work),),
    )
    mig2 = pgdm.Migration(
        version="20990101_000205",
        title="multi_b",
        ops=(pgdm.RunPython(name="work_b", fn=contending_work),),
    )

    task1 = asyncio.create_task(
        pgdm.upgrade_schema(pg_db, [mig1], schema=s1, policy=pgdm.MigrationPolicy(schemas=(s1, s2)))
    )
    await entered.wait()
    try:
        with pytest.raises(pgdm.MigrationLockError):
            await pgdm.upgrade_schema(
                pg_db,
                [mig2],
                schema=s2,
                policy=pgdm.MigrationPolicy(
                    schemas=(s2, s1),
                    lock_policy=pgdm.LockPolicy(lock_timeout="150ms", lock_retries=1),
                ),
            )
    finally:
        proceed.set()
        await task1
    assert not overlapped


async def test_multi_schema_advisory_lock_waits_and_recovers_on_release(
    pg_db: TestDB,
) -> None:
    s1, s2 = "wait_s1", "wait_s2"
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema=s1), pgdm.CreateSchema(schema=s2))

    entered = asyncio.Event()
    order: list[str] = []

    async def hold_briefly(_tx: pgd.Transaction) -> None:
        order.append("first_start")
        entered.set()
        await asyncio.sleep(0.15)
        order.append("first_end")

    async def run_second(_tx: pgd.Transaction) -> None:
        order.append("second")

    mig1 = pgdm.Migration(
        version="20990101_000208",
        title="wait_a",
        ops=(pgdm.RunPython(name="hold_briefly", fn=hold_briefly),),
    )
    mig2 = pgdm.Migration(
        version="20990101_000209",
        title="wait_b",
        ops=(pgdm.RunPython(name="run_second", fn=run_second),),
    )

    task1 = asyncio.create_task(
        pgdm.upgrade_schema(pg_db, [mig1], schema=s1, policy=pgdm.MigrationPolicy(schemas=(s1, s2)))
    )
    await entered.wait()
    # Second migration blocks on sorted advisory lock and succeeds once holder releases
    applied2 = await pgdm.upgrade_schema(
        pg_db,
        [mig2],
        schema=s2,
        policy=pgdm.MigrationPolicy(
            schemas=(s2, s1),
            lock_policy=pgdm.LockPolicy(lock_timeout="1s", lock_retries=1),
        ),
    )
    await task1
    assert [r.version for r in applied2] == ["20990101_000209"]
    assert order == ["first_start", "first_end", "second"]

    # Also verify retry recovery on advisory lock 55P03 even for retry_on_lock_timeout=False steps
    entered2 = asyncio.Event()
    order2: list[str] = []

    async def hold_for_retry(_tx: pgd.Transaction) -> None:
        order2.append("hold_start")
        entered2.set()
        await asyncio.sleep(0.12)
        order2.append("hold_end")

    async def run_after_retry(_tx: pgd.Transaction) -> None:
        order2.append("retried")

    mig3 = pgdm.Migration(
        version="20990101_000210",
        title="retry_a",
        ops=(pgdm.RunPython(name="hold_for_retry", fn=hold_for_retry),),
    )
    mig4 = pgdm.Migration(
        version="20990101_000211",
        title="retry_b",
        ops=(pgdm.RunPython(name="run_after_retry", fn=run_after_retry),),
    )
    task3 = asyncio.create_task(
        pgdm.upgrade_schema(
            pg_db, [mig1, mig3], schema=s1, policy=pgdm.MigrationPolicy(schemas=(s1, s2))
        )
    )
    await entered2.wait()
    applied4 = await pgdm.upgrade_schema(
        pg_db,
        [mig2, mig4],
        schema=s2,
        policy=pgdm.MigrationPolicy(
            schemas=(s2, s1),
            lock_policy=pgdm.LockPolicy(lock_timeout="50ms", lock_retries=5, lock_retry_delay=0.04),
        ),
    )
    await task3
    assert [r.version for r in applied4] == ["20990101_000211"]
    assert order2 == ["hold_start", "hold_end", "retried"]


async def test_baseline_schema_respects_active_running_migration_lock(pg_db: TestDB) -> None:
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema="core"))
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def hold_step(_tx: pgd.Transaction) -> None:
        entered.set()
        await proceed.wait()

    mig = pgdm.Migration(
        version="20990101_000206",
        title="active_migration",
        ops=(pgdm.RunPython(name="hold_step", fn=hold_step),),
    )
    task = asyncio.create_task(pgdm.upgrade_schema(pg_db, [mig], schema="core"))
    await entered.wait()
    try:
        with pytest.raises(pgdm.MigrationLockError):
            await pgdm.baseline_schema(pg_db, schema="core", title="concurrent_baseline")
    finally:
        proceed.set()
        with contextlib.suppress(pgd.PostgresError):
            await task


async def test_transaction_pool_mode_preserves_search_path_for_concurrent_index_expressions(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    sch = "txpool_expr"
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateSchema(schema=sch),
        pgdm.CreateTable(
            table=pgdm.TableSnapshot(
                name="note",
                schema=sch,
                columns=(
                    pgdm.ColumnSnapshot(
                        name="note_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgdm.ColumnSnapshot(name="body", pg_type="text"),
                ),
            )
        ),
        schema=sch,
    )
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE OR REPLACE FUNCTION "{sch}".norm_body(t text) '
        "RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT lower(t) $$;",
    )

    tx_pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=2,
        search_path=sch,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    try:
        mig = pgdm.Migration(
            version="20990101_000207",
            title="concurrent_expr_index",
            ops=(
                pgdm.CreateIndex(
                    table="note",
                    index=pgdm.IndexSnapshot(
                        name="idx_note_norm_body",
                        columns=("expr_0",),
                        exprs=(f'"{sch}".norm_body(body)',),
                    ),
                ),
            ),
        )
        applied = await pgdm.upgrade_schema(
            tx_pool, [mig], schema=sch, policy=pgdm.MigrationPolicy(online=True)
        )
        assert [r.version for r in applied] == ["20990101_000207"]
    finally:
        await tx_pool.close()
