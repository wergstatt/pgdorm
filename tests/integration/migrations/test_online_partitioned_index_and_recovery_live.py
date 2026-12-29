"""Live PostgreSQL tests for online partitioned indexes, lease heartbeats, and sync recovery."""

import asyncio
import importlib
import sys
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import (
    MigrationModeEnum,
    PgClass,
    PgIndex,
    PgNamespace,
    PgStatProgressCreateIndex,
    canonicalize_snapshot_with_pg,
)
from pgdorm.migrate._exec import (
    MigrationRecord,
    MigrationStatus,
    acquire_running,
    complete_migration,
    fail_migration,
)
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import TYPE_DORM_TABLES, DoorEvent, Dormitory, Region, Room
from tests.test_support.onboarding import load_sql_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _is_index_valid(pool: pgd.Pool, schema: str, index_name: str) -> bool:
    row = await pool.one(
        pgd.select(PgIndex)
        .join(PgClass, on=PgClass.oid == PgIndex.indexrelid)
        .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
        .columns(PgIndex.indisvalid)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == index_name))
    )
    return bool(row[0])


async def test_online_partitioned_create_index_empty_leaves_subpartition_and_idempotent(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(*TYPE_DORM_TABLES, Region, Dormitory, Room, DoorEvent)

    # 1. Partitioned table with 0 partitions creates valid parent index cleanly.
    idx_empty = pgdm.IndexSnapshot(name="ix_door_event_empty_badge", columns=("badge_code",))
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateIndex(table="door_event", index=idx_empty, partitioned=True),
        schema="security",
        online=True,
    )
    assert await _is_index_valid(pg_db, "security", "ix_door_event_empty_badge") is True

    # 2. Add 2 leaf partitions AND a 2-level sub-partitioned child.
    await pg_db.create_partitions(
        DoorEvent,
        [
            (
                "door_event_2026_01",
                pgd.PartitionBounds.range(
                    datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
                ),
            ),
            (
                "door_event_2026_02",
                pgd.PartitionBounds.range(
                    datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)
                ),
            ),
        ],
    )
    load_sql_schema(
        pg_db,
        pg_info,
        "CREATE TABLE security.door_event_2026_q2 PARTITION OF security.door_event "
        "FOR VALUES FROM ('2026-04-01+00') TO ('2026-07-01+00') PARTITION BY RANGE (scanned_at);"
        "CREATE TABLE security.door_event_2026_04 PARTITION OF security.door_event_2026_q2 "
        "FOR VALUES FROM ('2026-04-01+00') TO ('2026-05-01+00');",
    )

    idx_tree = pgdm.IndexSnapshot(name="ix_door_event_tree_room", columns=("room_id",))
    op = pgdm.CreateIndex(table="door_event", index=idx_tree, partitioned=True)
    await pgdm.apply_ddl(pg_db, op, schema="security", online=True)
    assert await _is_index_valid(pg_db, "security", "ix_door_event_tree_room") is True

    # 3. Re-running online partitioned CREATE INDEX is idempotent.
    await pgdm.apply_ddl(pg_db, op, schema="security", online=True)
    assert await _is_index_valid(pg_db, "security", "ix_door_event_tree_room") is True

    # 4. Online partitioned CREATE INDEX inside an open Transaction is rejected.
    idx_tx = pgdm.IndexSnapshot(name="ix_door_event_tx_guard", columns=("weight_kg",))
    step = pgdm.compile_plan(
        [pgdm.CreateIndex(table="door_event", index=idx_tx, partitioned=True)],
        schema="security",
        online=True,
    ).steps[0]
    with pytest.raises(pgdm.MigrationError, match="inside a Transaction"):
        async with pg_db.transaction() as tx:
            await pgdm.execute_step(tx, step)

    # 5. Missing partitioned table falls through cleanly and raises PostgresError (42P01);
    # non-matching parent OIDs are ignored by _fetch_attached_child_tables.
    with pytest.raises(pgd.errors.PostgresError) as missing_exc:
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateIndex(table="nonexistent_part_table", index=idx_empty, partitioned=True),
            schema="security",
            online=True,
        )
    assert missing_exc.value.sqlstate == "42P01"
    fetch_attached = importlib.import_module(
        "pgdorm.migrate._exec._partition_index"
    )._fetch_attached_child_tables
    assert await fetch_attached(pg_db, {0: ("other", "ix_door_event_tree_room")}) == set()


async def test_online_create_index_refuses_active_build_and_cleans_dead_invalid(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Region, Dormitory)
    r1 = await pg_db.insert(Region(code="R1", name="Savanna"))
    await pg_db.insert(Region(code="R2", name="Savanna"))
    await pg_db.insert(
        Dormitory(
            region_id=r1.region_id,
            code="D1",
            name="DuplicateDorm",
            city="Maun",
            country="BW",
            timezone="Africa/Gaborone",
            opened_on=date(2020, 1, 1),
        )
    )
    d2 = await pg_db.insert(
        Dormitory(
            region_id=r1.region_id,
            code="D2",
            name="DuplicateDorm",
            city="Maun",
            country="BW",
            timezone="Africa/Gaborone",
            opened_on=date(2020, 1, 1),
        )
    )

    # Create a dead INVALID index on Dormitory via a failing UNIQUE CONCURRENTLY build.
    dead_idx = pgdm.IndexSnapshot(name="ix_dorm_dead_name", columns=("name",), unique=True)
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateIndex(table="dormitory", index=dead_idx),
            schema="core",
            online=True,
        )
    assert await _is_index_valid(pg_db, "core", "ix_dorm_dead_name") is False
    # Resolve the duplicate so rebuilding ix_dorm_dead_name succeeds once cleaned up.
    await pg_db.execute(
        pgd.update(Dormitory)
        .set(name="UniqueDorm")
        .where(Dormitory.dormitory_id == d2.dormitory_id)
    )

    live_idx = pgdm.IndexSnapshot(name="ix_region_live_build", columns=("name",))
    pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=4, search_path="core", pool_mode=pg_info.pool_mode
    )
    try:
        async with pool.transaction() as blocker_tx:
            # Hold RowExclusiveLock on core.region in READ COMMITTED so CREATE INDEX CONCURRENTLY
            # publishes an active progress row and pauses in phase 2 without blocking Dormitory.
            await blocker_tx.execute(
                pgd.update(Region).set(name="Savanna").where(Region.region_id == r1.region_id)
            )
            build_task = asyncio.create_task(
                pgdm.apply_ddl(
                    pool,
                    pgdm.CreateIndex(table="region", index=live_idx),
                    schema="core",
                    online=True,
                )
            )
            try:
                for _ in range(200):
                    prog = await pool.all(
                        pgd.select(PgStatProgressCreateIndex).columns(
                            PgStatProgressCreateIndex.index_relid
                        )
                    )
                    if prog and prog[0][0]:
                        idx_row = await pool.one_or_none(
                            pgd.select(PgIndex)
                            .join(PgClass, on=PgClass.oid == PgIndex.indexrelid)
                            .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
                            .columns(PgIndex.indisvalid)
                            .where(
                                (PgNamespace.nspname == "core")
                                & (PgClass.relname == "ix_region_live_build")
                            )
                        )
                        if idx_row is not None and not idx_row[0]:
                            break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail(
                        "CREATE INDEX CONCURRENTLY did not enter pg_stat_progress_create_index"
                    )

                # Active builder on core.region must NOT be dropped (matches index_relid).
                with pytest.raises(pgdm.MigrationLockError, match="currently being built"):
                    await pgdm.apply_ddl(
                        pool,
                        pgdm.CreateIndex(table="region", index=live_idx),
                        schema="core",
                        online=True,
                    )

                # Truly dead INVALID index on core.dormitory does NOT match active index_relid,
                # so cleanup drops and rebuilds it cleanly.
                await pgdm.apply_ddl(
                    pool,
                    pgdm.CreateIndex(table="dormitory", index=dead_idx),
                    schema="core",
                    online=True,
                )
                assert await _is_index_valid(pool, "core", "ix_dorm_dead_name") is True
            except BaseException:
                build_task.cancel()
                raise
        await build_task
        assert await _is_index_valid(pool, "core", "ix_region_live_build") is True
    finally:
        await pool.close()


async def test_lease_heartbeat_renews_and_stolen_lease_fails_fast(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pgdm.ensure_pgdorm_schema(pg_db)
    await pgdm.sync_schema(pg_db, (Region,), schema="core", title="init_region")

    pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=2,
        search_path="core",
        pool_mode=pg_info.pool_mode,
        config=pgd.PoolConfig(acquire_timeout=0.05),
    )
    try:
        # 1. Heartbeat tolerates transient pool saturation and keeps renewing a short lease.
        seen_leases: list[datetime | None] = []

        async def _observe_heartbeat(p: pgd.Pool) -> None:
            r1 = await p.one(
                pgd.select(MigrationRecord)
                .columns(MigrationRecord.lease_expires_at)
                .where(MigrationRecord.version == "20261201_aaaaaa")
            )
            seen_leases.append(r1[0])
            # Briefly saturate all 2 connections across one heartbeat tick so PoolTimeoutError
            # is absorbed cleanly without killing the background renewer.
            async with p.transaction() as t1, p.transaction() as t2:
                await t1.scalar(pgd.select_expr(pgd.lit(1)))
                await t2.scalar(pgd.select_expr(pgd.lit(1)))
                await asyncio.sleep(0.45)
            await asyncio.sleep(0.55)
            r2 = await p.one(
                pgd.select(MigrationRecord)
                .columns(MigrationRecord.lease_expires_at)
                .where(MigrationRecord.version == "20261201_aaaaaa")
            )
            seen_leases.append(r2[0])

        mig_hb = pgdm.Migration(
            version="20261201_aaaaaa",
            title="heartbeat_step",
            ops=(pgdm.RunPython(name="sleep_hb", fn=_observe_heartbeat, atomic=False),),
        )
        await pgdm.upgrade_schema(
            pool,
            (mig_hb,),
            schema="core",
            policy=pgdm.MigrationPolicy(lock_policy=pgdm.LockPolicy(lease_seconds=1)),
        )
        assert seen_leases[0] is not None
        assert seen_leases[1] is not None
        assert seen_leases[1] >= seen_leases[0]

        # 2. Reclaimed/stolen lease causes heartbeat to abort before the next step runs.
        step2_ran = False

        async def _steal_lease(p: pgd.Pool) -> None:
            await p.execute(
                pgd.update(MigrationRecord)
                .set(
                    migration_status_type_id=MigrationStatus.FAILED,
                    locked_by=None,
                    lease_expires_at=None,
                )
                .where(MigrationRecord.version == "20261202_bbbbbb")
            )
            await asyncio.sleep(0.5)

        async def _should_not_run(_p: pgd.Pool) -> None:
            nonlocal step2_ran
            step2_ran = True

        mig_stolen = pgdm.Migration(
            version="20261202_bbbbbb",
            title="stolen_lease_step",
            ops=(
                pgdm.RunPython(name="steal", fn=_steal_lease, atomic=False),
                pgdm.RunPython(name="after_steal", fn=_should_not_run, atomic=False),
            ),
        )
        with pytest.raises(pgdm.MigrationLockError, match="lease"):
            await pgdm.upgrade_schema(
                pool,
                (mig_hb, mig_stolen),
                schema="core",
                policy=pgdm.MigrationPolicy(lock_policy=pgdm.LockPolicy(lease_seconds=1)),
            )
        assert step2_ran is False
    finally:
        await pool.close()


async def test_resumable_sync_drift_recovery_and_versioned_failure_detail(pg_db: TestDB) -> None:
    await pgdm.baseline_schema(pg_db, (), schema="ops", title="ops_base")
    base_rec = await pgdm.sync_schema(pg_db, (Region,), schema="core", title="base_region")
    assert base_rec is not None

    # Simulate an interrupted SYNC run (failed ledger record + partial table created).
    sync_plan = replace(
        pgdm.compile_plan((), schema="core", version="20261203_sync01", title="interrupted"),
        before_snapshot_hash=base_rec.after_snapshot_hash,
    )
    rec_id = await acquire_running(
        pg_db,
        target_schema="core",
        plan=sync_plan,
        mode=MigrationModeEnum.SYNC,
        parent_version=None,
        start_detail="start interrupted sync",
    )
    await fail_migration(
        pg_db,
        migration_record_id=rec_id,
        duration_ms=10,
        error_detail="power cut mid-sync",
    )
    await pg_db.create_all(Dormitory)

    # Next sync_schema(allow_drift=False) resumes cleanly across the failed SYNC.
    await pgdm.sync_schema(
        pg_db,
        (Region, Dormitory),
        schema="core",
        title="resume_sync",
        policy=pgdm.MigrationPolicy(allow_drift=False),
    )
    drift = await pgdm.check_drift(pg_db, tables=(Region, Dormitory), schema="core")
    assert drift.in_sync is True

    # Failed VERSIONED migration surfaces failed slug & error detail in DriftError.
    ver_plan = pgdm.compile_plan((), schema="core", version="20261204_ver001", title="broken_ver")
    ver_rec_id = await acquire_running(
        pg_db,
        target_schema="core",
        plan=ver_plan,
        mode=MigrationModeEnum.VERSIONED,
        parent_version=None,
        start_detail="start broken versioned",
    )
    await fail_migration(
        pg_db,
        migration_record_id=ver_rec_id,
        duration_ms=5,
        error_detail="constraint check failed",
    )
    await pg_db.drop_all(Dormitory)
    with pytest.raises(pgdm.DriftError, match="broken_ver"):
        await pgdm.sync_schema(
            pg_db,
            (Region, Dormitory),
            schema="core",
            title="blocked_by_versioned_fail",
            policy=pgdm.MigrationPolicy(allow_drift=False),
        )


async def test_concurrent_bootstrap_create_all_policy_canon_and_stale_parent_guard(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    # Deterministic concurrent ensure_pgdorm_schema: hold the bootstrap advisory lock until two
    # independent pools have both passed the pre-lock check and queued behind the lock, so the
    # second waiter always exercises the post-lock double-checked layout fast-path.
    pool_a = await pgd.Pool.connect(pg_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    pool_b = await pgd.Pool.connect(pg_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    try:
        async with pg_db.transaction() as holder_tx:
            await holder_tx.scalar(
                pgd.select_expr(
                    pgd.func(
                        "pg_advisory_xact_lock", pgd.func("hashtext", "pgdorm:_pgdm_bootstrap")
                    )
                )
            )
            t1 = asyncio.create_task(pgdm.ensure_pgdorm_schema(pool_a))
            t2 = asyncio.create_task(pgdm.ensure_pgdorm_schema(pool_b))
            for _ in range(200):
                sa, sb = pool_a.stats(), pool_b.stats()
                if (
                    sa.connections_in_use == 1
                    and sa.queries_executed >= 1
                    and sb.connections_in_use == 1
                    and sb.queries_executed >= 1
                ):
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("Concurrent bootstrap waiters did not queue behind advisory lock")
        await asyncio.gather(t1, t2)
    finally:
        await pool_a.close()
        await pool_b.close()
    await pgdm.ensure_pgdorm_schema(pg_db)
    await asyncio.gather(
        pg_db.create_all(Region, Dormitory),
        pg_db.create_all(Region, Dormitory),
    )
    snap = pgdm.snapshot_from_tables(Region, Dormitory, schema="core")
    c1, c2 = await asyncio.gather(
        canonicalize_snapshot_with_pg(pg_db, snap),
        canonicalize_snapshot_with_pg(pg_db, snap),
    )
    assert c1.tables.keys() == c2.tables.keys()

    # Stale parent_version is rejected after acquiring the lock (linearizability check).
    p1 = pgdm.compile_plan((), schema="core", version="20261205_aaaaaa", title="first")
    r1 = await acquire_running(
        pg_db,
        target_schema="core",
        plan=p1,
        mode=MigrationModeEnum.VERSIONED,
        parent_version=None,
        start_detail="first",
        verify_parent=True,
    )
    await complete_migration(
        pg_db, migration_record_id=r1, snapshot=snap, duration_ms=1, detail="done"
    )

    p2 = pgdm.compile_plan((), schema="core", version="20261205_bbbbbb", title="stale_parent")
    with pytest.raises(pgdm.HistoryDivergenceError, match="changed"):
        await acquire_running(
            pg_db,
            target_schema="core",
            plan=p2,
            mode=MigrationModeEnum.VERSIONED,
            parent_version="20260101_000000",
            start_detail="stale",
            verify_parent=True,
        )


async def test_cli_upgrade_prints_unrendered_changes_hint(
    pg_db: TestDB,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await pgdm.ensure_pgdorm_schema(pg_db)
    app_file = tmp_path / "hint_app.py"
    app_file.write_text(
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n"
        "APP = pgdm.MigrationApp(schemas=('core',), tables=(Region,), migrations=())\n",
        encoding="utf-8",
    )

    sys.path.insert(0, str(tmp_path))
    try:
        rc = await pgdm.run_cli(
            ["migration", "upgrade", "--app", "hint_app:APP", "--dsn", pg_db.dsn]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "unrendered" in out.lower() or "migration render" in out.lower()

        # Once live DB matches APP.tables, no unrendered hint is printed.
        await pg_db.create_all(Region)
        rc_clean = await pgdm.run_cli(
            ["migration", "upgrade", "--app", "hint_app:APP", "--dsn", pg_db.dsn]
        )
        assert rc_clean == 0
        out_clean = capsys.readouterr().out
        assert "unrendered" not in out_clean.lower()
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("hint_app", None)
