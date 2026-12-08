import asyncio
import contextlib
from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region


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
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    blocker_pool = await pg.Pool.connect(
        pg_db.dsn, max_size=2, search_path="core", pool_mode=pg_info.pool_mode
    )
    mig = pgm.Migration(
        version="20990101_000201",
        title="concurrent_index_under_write_tx",
        ops=(
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(name="idx_region_name_conc", columns=("name",)),
            ),
        ),
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.execute(pg.insert(Region).values(Region(code="BLK", name="Blocker")))
            with pytest.raises((pgm.MigrationLockError, pg.PostgresError)):
                await asyncio.wait_for(
                    pgm.upgrade_schema(
                        pg_db,
                        [mig],
                        schema="core",
                        online=True,
                        lock_policy=pgm.LockPolicy(
                            lock_timeout="50ms",
                            statement_timeout="100ms",
                            lock_retries=1,
                            lock_retry_delay=0.01,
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
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    blocker_pool = await pg.Pool.connect(
        pg_db.dsn, max_size=2, search_path="core", pool_mode=pg_info.pool_mode
    )
    mig_a = pgm.Migration(
        version="20990101_000202",
        title="stale_concurrent_index",
        ops=(
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(name="idx_region_name_stale", columns=("name",)),
            ),
        ),
    )
    mig_b = pgm.Migration(
        version="20990101_000203",
        title="reclaimed_table",
        ops=(
            pgm.CreateTable(
                table=pgm.TableSnapshot(
                    name="reclaim_marker",
                    schema="core",
                    columns=(
                        pgm.ColumnSnapshot(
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
            await btx.execute(pg.insert(Region).values(Region(code="HOLD", name="Holder")))
            task_a = asyncio.create_task(
                pgm.upgrade_schema(
                    pg_db,
                    [mig_a],
                    schema="core",
                    online=True,
                    lock_policy=pgm.LockPolicy(lease_seconds=0),
                )
            )
            await asyncio.sleep(0.15)
            await pgm.upgrade_schema(pg_db, [mig_b], schema="core")

        with contextlib.suppress(pgm.MigrationError, pg.PostgresError):
            await task_a

        snap = await pgm.introspect_schema(pg_db, "core")
        assert "idx_region_name_stale" not in [i.name for i in snap.tables["region"].indexes]
    finally:
        await blocker_pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Migration locking keys only on primary target_schema, allowing two concurrent "
        "multi-schema migrations over overlapping schemas to execute simultaneously"
    ),
)
async def test_multi_schema_migrations_mutually_exclude_overlapping_schemas(
    pg_db: TestDB,
) -> None:
    s1, s2 = "lock_s1", "lock_s2"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=s1), pgm.CreateSchema(schema=s2))

    active = 0
    overlapped = False

    async def tracked_work(_tx: pg.Transaction) -> None:
        nonlocal active, overlapped
        active += 1
        if active > 1:
            overlapped = True
        await asyncio.sleep(0.15)
        active -= 1

    mig1 = pgm.Migration(
        version="20990101_000204",
        title="multi_a",
        ops=(pgm.RunPython(name="work_a", fn=tracked_work),),
    )
    mig2 = pgm.Migration(
        version="20990101_000205",
        title="multi_b",
        ops=(pgm.RunPython(name="work_b", fn=tracked_work),),
    )

    results = await asyncio.gather(
        pgm.upgrade_schema(pg_db, [mig1], schema=s1, schemas=(s1, s2)),
        pgm.upgrade_schema(pg_db, [mig2], schema=s2, schemas=(s2, s1)),
        return_exceptions=True,
    )
    assert not overlapped
    assert any(isinstance(r, pgm.MigrationLockError) for r in results)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "baseline_schema neither acquires nor checks the RUNNING lock, writing an APPLIED "
        "baseline while another migration is active and crashing its completion"
    ),
)
async def test_baseline_schema_respects_active_running_migration_lock(pg_db: TestDB) -> None:
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema="core"))
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def hold_step(_tx: pg.Transaction) -> None:
        entered.set()
        await proceed.wait()

    mig = pgm.Migration(
        version="20990101_000206",
        title="active_migration",
        ops=(pgm.RunPython(name="hold_step", fn=hold_step),),
    )
    task = asyncio.create_task(pgm.upgrade_schema(pg_db, [mig], schema="core"))
    await entered.wait()
    try:
        with pytest.raises(pgm.MigrationLockError):
            await pgm.baseline_schema(pg_db, schema="core", title="concurrent_baseline")
    finally:
        proceed.set()
        with contextlib.suppress(pg.PostgresError):
            await task


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Non-transactional CONCURRENTLY index steps omit pooler_search_path under "
        "PoolMode.TRANSACTION, failing with SQLSTATE 42883 on schema-local functions"
    ),
)
async def test_transaction_pool_mode_preserves_search_path_for_concurrent_index_expressions(
    pg_db: TestDB,
) -> None:
    sch = "txpool_expr"
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateSchema(schema=sch),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="note",
                schema=sch,
                columns=(
                    pgm.ColumnSnapshot(
                        name="note_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pgm.ColumnSnapshot(name="body", pg_type="text"),
                ),
            )
        ),
        pgm.CreateOrReplaceFunction(
            schema=sch,
            name="norm_body",
            identity_args="text",
            definition=(
                f'CREATE OR REPLACE FUNCTION "{sch}".norm_body(t text) '
                "RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT lower(t) $$"
            ),
        ),
        schema=sch,
    )

    tx_pool = await pg.Pool.connect(
        pg_db.dsn,
        max_size=2,
        search_path=sch,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    try:
        mig = pgm.Migration(
            version="20990101_000207",
            title="concurrent_expr_index",
            ops=(
                pgm.CreateIndex(
                    table="note",
                    index=pgm.IndexSnapshot(
                        name="idx_note_norm_body",
                        columns=("expr_0",),
                        exprs=("norm_body(body)",),
                    ),
                ),
            ),
        )
        applied = await pgm.upgrade_schema(tx_pool, [mig], schema=sch, online=True)
        assert [r.version for r in applied] == ["20990101_000207"]
    finally:
        await tx_pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "scaffold_from_db silently downgrades ON DELETE SET NULL (col) to OnDelete.NO_ACTION "
        "and drops NOT ENFORCED and UNLOGGED table/constraint modifiers"
    ),
)
async def test_live_scaffold_from_db_preserves_fk_set_null_cols_not_enforced_and_unlogged(
    pg_db: TestDB,
) -> None:
    sch = "legacy_scaf"
    tbl = pgm.TableSnapshot(
        name="orders",
        schema=sch,
        columns=(
            pgm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="amount", pg_type="integer"),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_orders_parent",
                columns=("parent_id",),
                ref_schema=sch,
                ref_table="orders",
                ref_columns=("id",),
                on_delete='SET NULL ("parent_id")',
                enforced=False,
            ),
        ),
        checks=(pgm.CheckSnapshot(name="ck_orders_amount", expr_sql="amount > 0", enforced=False),),
    )
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=sch), pgm.CreateTable(table=tbl), schema=sch)
    cur_snap = await pgm.introspect_schema(pg_db, sch)
    unlogged_ops = pgm.diff_snapshots(
        cur_snap,
        replace(
            cur_snap,
            tables={**cur_snap.tables, "orders": replace(cur_snap.tables["orders"], unlogged=True)},
        ),
    )
    await pgm.apply_ddl(pg_db, *unlogged_ops, schema=sch)

    result = await pgm.scaffold_from_db(pg_db, schema=sch)
    assert "OnDelete.SET_NULL" in result.code
    assert "OnDelete.NO_ACTION" not in result.code
    assert "enforced=False" in result.code
    assert "unlogged=True" in result.code


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Multi-schema scaffold_from_db queries TypeTable rows from target_schema using the "
        "schema-qualified key as a bare table name, crashing with SQLSTATE 42P01"
    ),
)
async def test_multi_schema_scaffold_from_db_reads_type_table_rows_from_own_schema(
    pg_db: TestDB,
) -> None:
    s1, s2 = "scaf_primary", "scaf_lookup"
    lookup_tbl = pgm.TableSnapshot(
        name="status_type",
        schema=s2,
        columns=(
            pgm.ColumnSnapshot(name="status_type_id", pg_type="integer", primary_key=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_status_type_code", columns=("code",)),),
    )
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateSchema(schema=s1),
        pgm.CreateSchema(schema=s2),
        pgm.CreateTable(table=lookup_tbl),
        pgm.SyncTypeTable(
            table="status_type",
            schema=s2,
            pk_column="status_type_id",
            pk_pg_type="integer",
            seeds=(("1", "open"), ("2", "closed")),
        ),
        schema=s1,
    )

    result = await pgm.scaffold_from_db(
        pg_db,
        schema=s1,
        schemas=(s1, s2),
        type_tables=frozenset({f"{s2}.status_type"}),
    )
    assert "OPEN = 1" in result.code
    assert "CLOSED = 2" in result.code
