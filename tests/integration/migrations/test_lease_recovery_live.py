"""Live PostgreSQL integration tests for SIGKILL crash recovery and lease safety."""

import asyncio
import importlib
import os
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import IsolationLevel
from pgdorm.migrate.enums import MigrationModeEnum
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

REPO_ROOT = Path(__file__).resolve().parents[3]


def _direct_dsn_for_db(pg_db: TestDB, pg_info: PgContainerInfo) -> str:
    db_name = pg_db.dsn.rsplit("/", 1)[1]
    if pg_info.admin_dsn:
        return f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}"
    return pg_db.dsn


def _subproc_env() -> dict[str, str]:
    env = dict(os.environ)
    py_paths = [str(REPO_ROOT / "python"), str(REPO_ROOT / "examples"), str(REPO_ROOT)]
    if existing := env.get("PYTHONPATH"):
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    return env


async def _wait_for_running_with_applied_step(
    pg_db: TestDB,
    *,
    schema: str,
    expected_op_kind: str,
    proc: asyncio.subprocess.Process,
    timeout_s: float = 15.0,
) -> pgdm.MigrationRecord:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.returncode is not None:
            out_b, err_b = await proc.communicate()
            raise AssertionError(
                f"Migration worker exited early with code {proc.returncode}:\n"
                f"{out_b.decode()}\n{err_b.decode()}"
            )
        running = await pg_db.one_or_none(
            pgd.select(pgdm.MigrationRecord)
            .where(
                pgdm.MigrationRecord.target_schema == schema,
                pgdm.MigrationRecord.migration_status_type_id == pgdm.MigrationStatus.RUNNING,
            )
            .order_by(pgdm.MigrationRecord.migration_record_id.desc())
            .limit(1)
        )
        if running is not None:
            steps = await pgdm.migration_steps(
                pg_db, migration_record_id=running.migration_record_id
            )
            if any(
                s.op_kind == expected_op_kind
                and s.migration_status_type_id is pgdm.MigrationStatus.APPLIED
                for s in steps
            ):
                return running
        await asyncio.sleep(0.05)
    proc.kill()
    out_b, err_b = await proc.communicate()
    raise AssertionError(
        f"Timed out waiting for RUNNING migration with applied '{expected_op_kind}':\n"
        f"{out_b.decode()}\n{err_b.decode()}"
    )


async def test_sigkill_during_upgrade_blocks_while_valid_and_resumes_after_expiry(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    """Kill a live upgrade subprocess during CIC; verify active lock error then clean resume."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_sigkill_upgrade", schema="core")
    await pg_db.execute(pgd.insert(Region).values(Region(code="K1", name="Savanna")))

    snap_before = await pgdm.introspect_schema(pg_db, "core")
    reg_before = snap_before.tables["region"]
    reg_after = replace(
        reg_before,
        columns=(
            *reg_before.columns,
            pgdm.ColumnSnapshot(name="kill_note", pg_type="text", nullable=True),
        ),
        indexes=(
            *reg_before.indexes,
            pgdm.IndexSnapshot(name="ix_region_kill_note", columns=("kill_note",)),
        ),
    )
    snap_after = replace(snap_before, tables={**snap_before.tables, "region": reg_after})

    version = pgdm.new_migration_version()
    mig = pgdm.Migration(
        version=version,
        title="add_kill_note_and_cic_idx",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="kill_note", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_kill_note", columns=("kill_note",)),
            ),
        ),
        before_snapshot_hash=snap_before.canonical_hash(),
        after_snapshot_hash=snap_after.canonical_hash(),
    )

    worker_script = tmp_path / "upgrade_worker.py"
    worker_script.write_text(
        "import asyncio, sys\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "async def main() -> None:\n"
        "    dsn, version, before_h, after_h = sys.argv[1:5]\n"
        "    col = pgdm.ColumnSnapshot(name='kill_note', pg_type='text', nullable=True)\n"
        "    idx = pgdm.IndexSnapshot(name='ix_region_kill_note', columns=('kill_note',))\n"
        "    mig = pgdm.Migration(\n"
        "        version=version,\n"
        '        title="add_kill_note_and_cic_idx",\n'
        '        ops=(pgdm.AddColumn(table="region", column=col),\n'
        '             pgdm.CreateIndex(table="region", index=idx)),\n'
        "        before_snapshot_hash=before_h,\n"
        "        after_snapshot_hash=after_h,\n"
        "    )\n"
        "    pol = pgdm.MigrationPolicy(\n"
        '        lock_policy=pgdm.LockPolicy(lease_seconds=2, statement_timeout="60s")\n'
        "    )\n"
        "    async with await pgd.Pool.connect(dsn, max_size=2) as pool:\n"
        '        await pgdm.upgrade_schema(pool, [mig], schema="core", policy=pol)\n'
        "asyncio.run(main())\n",
        encoding="utf-8",
    )

    direct_dsn = _direct_dsn_for_db(pg_db, pg_info)
    proc: asyncio.subprocess.Process | None = None
    try:
        # Hold a REPEATABLE READ snapshot on an unrelated table so AddColumn commits cleanly
        # while CREATE INDEX CONCURRENTLY must wait for this transaction's xmin snapshot.
        async with pg_db.transaction(
            pgd.TxOptions(isolation=IsolationLevel.REPEATABLE_READ)
        ) as blocker:
            await blocker.all(
                pgd.select(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
            )
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(worker_script),
                direct_dsn,
                version,
                snap_before.canonical_hash(),
                snap_after.canonical_hash(),
                env=_subproc_env(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            killed_rec = await _wait_for_running_with_applied_step(
                pg_db, schema="core", expected_op_kind="add_column", proc=proc
            )

            # While lease is active, a second runner gets MigrationLockError (not hash mismatch).
            with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
                await pgdm.upgrade_schema(pg_db, [mig], schema="core")

            proc.kill()
            await proc.wait()
            proc = None

        # Even right after SIGKILL, while lease_seconds=2 has not expired yet, runner rejects.
        with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
            await pgdm.upgrade_schema(pg_db, [mig], schema="core")

        # Wait for genuine lease expiry without manually mutating _pgdm.migration_record.
        await asyncio.sleep(2.3)

        resumed = await pgdm.upgrade_schema(pg_db, [mig], schema="core")
        assert len(resumed) == 1
        assert resumed[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
        assert resumed[0].after_snapshot_hash == snap_after.canonical_hash()

        reclaimed = await pg_db.one(
            pgd.select(pgdm.MigrationRecord).where(
                pgdm.MigrationRecord.migration_record_id == killed_rec.migration_record_id
            )
        )
        assert reclaimed.migration_status_type_id is pgdm.MigrationStatus.FAILED
        assert reclaimed.error_detail == "Migration lease expired and was reclaimed"

        events = await pgdm.migration_events(
            pg_db, migration_record_id=resumed[0].migration_record_id
        )
        assert [e.migration_event_type_id for e in events] == [
            pgdm.MigrationEventType.START,
            pgdm.MigrationEventType.STEP_SKIP,
            pgdm.MigrationEventType.STEP_OK,
            pgdm.MigrationEventType.COMPLETE,
        ]
        live_snap = await pgdm.introspect_schema(pg_db, "core")
        assert live_snap.canonical_hash() == snap_after.canonical_hash()
        assert any(
            i.name == "ix_region_kill_note" and i.valid for i in live_snap.tables["region"].indexes
        )
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_sigkill_during_sync_blocks_while_valid_and_resumes_after_expiry(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    """Kill a live sync_schema subprocess during CIC; verify active lock error then clean resume."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_sigkill_sync", schema="core")
    await pg_db.execute(pgd.insert(Region).values(Region(code="S1", name="Delta")))
    # Remove parent_region_id + its FK/index and baseline that live state so sync_schema
    # has both a transactional AddColumn and a non-transactional CREATE INDEX CONCURRENTLY.
    reg_snap = (await pgdm.introspect_schema(pg_db, "core")).tables["region"]
    drop_ops = (
        *(pgdm.DropConstraint(table="region", name=fk.name) for fk in reg_snap.foreign_keys),
        *(pgdm.DropIndex(table="region", name=ix.name) for ix in reg_snap.indexes),
        pgdm.DropColumn(table="region", column="parent_region_id"),
    )
    await pgdm.apply_ddl(pg_db, *drop_ops, schema="core")
    await pg_db.execute(
        pgd.delete(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
    )
    await pgdm.baseline_schema(pg_db, schema="core", title="base_without_parent")

    worker_script = tmp_path / "sync_worker.py"
    worker_script.write_text(
        "import asyncio, sys\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n"
        "async def main() -> None:\n"
        "    dsn = sys.argv[1]\n"
        "    pol = pgdm.MigrationPolicy(\n"
        '        lock_policy=pgdm.LockPolicy(lease_seconds=2, statement_timeout="60s")\n'
        "    )\n"
        "    async with await pgd.Pool.connect(dsn, max_size=2) as pool:\n"
        "        await pgdm.sync_schema(\n"
        '            pool, (Region,), schema="core", title="sync_add_parent", policy=pol\n'
        "        )\n"
        "asyncio.run(main())\n",
        encoding="utf-8",
    )

    direct_dsn = _direct_dsn_for_db(pg_db, pg_info)
    proc: asyncio.subprocess.Process | None = None
    try:
        async with pg_db.transaction(
            pgd.TxOptions(isolation=IsolationLevel.REPEATABLE_READ)
        ) as blocker:
            await blocker.all(
                pgd.select(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
            )
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(worker_script),
                direct_dsn,
                env=_subproc_env(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            killed_rec = await _wait_for_running_with_applied_step(
                pg_db, schema="core", expected_op_kind="add_column", proc=proc
            )

            with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
                await pgdm.sync_schema(pg_db, (Region,), schema="core", title="second_sync")

            proc.kill()
            await proc.wait()
            proc = None

        with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
            await pgdm.sync_schema(pg_db, (Region,), schema="core", title="second_sync_post_kill")

        await asyncio.sleep(2.3)

        resumed = await pgdm.sync_schema(pg_db, (Region,), schema="core", title="resume_sync")
        assert resumed is not None
        assert resumed.migration_status_type_id is pgdm.MigrationStatus.APPLIED

        reclaimed = await pg_db.one(
            pgd.select(pgdm.MigrationRecord).where(
                pgdm.MigrationRecord.migration_record_id == killed_rec.migration_record_id
            )
        )
        assert reclaimed.migration_status_type_id is pgdm.MigrationStatus.FAILED
        assert reclaimed.error_detail == "Migration lease expired and was reclaimed"

        drift = await pgdm.check_drift(pg_db, tables=(Region,), schema="core")
        assert drift.in_sync
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_reclaim_protects_unrelated_session_and_cancels_verified_migration_backend(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Reclaim must never cancel an unrelated session, yet cancels a verified hung migration."""
    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    await pgdm.ensure_pgdorm_schema(pg_db)
    direct_dsn = _direct_dsn_for_db(pg_db, pg_info)

    # Part A: An expired lease pointing at an unrelated session's PID (both without and with
    # matching backend_start, modeling PID reuse & PgBouncer connection reuse) must NOT cancel it.
    async with await pgd.Pool.connect(direct_dsn, max_size=1) as other_pool:
        other_pid, other_start = await other_pool.one(
            pgd.select_expr(
                pgd.func("pg_backend_pid", returns=int),
                ledger_mod._pg_backend_start_expr(),
            )
        )
        assert other_start is not None

        for idx, b_start in enumerate((None, other_start)):
            sch = f"unrel_{idx}"
            await pg_db.execute(
                pgd.insert(pgdm.MigrationRecord).values(
                    target_schema=sch,
                    version=f"20990101_00001{idx}",
                    title=f"expired_unrelated_{idx}",
                    migration_mode_type_id=int(pgdm.MigrationMode.VERSIONED),
                    migration_status_type_id=int(pgdm.MigrationStatus.RUNNING),
                    checksum=uuid4(),
                    locked_by="crashed:99",
                    lease_expires_at=pgd.func("now", returns=datetime)
                    - pgd.lit(timedelta(minutes=5)),
                    backend_pid=int(other_pid),
                    backend_start=b_start,
                )
            )
            sleep_task = asyncio.create_task(
                other_pool.scalar(
                    pgd.select_expr(pgd.func("pg_sleep", 0.6)).allow_unprobeable(
                        reason="hold unrelated backend busy during lease reclaim"
                    )
                )
            )
            await asyncio.sleep(0.1)
            reclaimed_cnt = await ledger_mod.MigrationLease.reclaim(pg_db, sch)
            assert reclaimed_cnt == 1
            # Unrelated query completes cleanly with zero QueryCanceledError.
            await sleep_task

    # Part B: A genuinely hung migration backend matching (pid, backend_start, application_name)
    # IS canceled when its expired lease is reclaimed.
    async with await pgd.Pool.connect(direct_dsn, max_size=1) as hung_pool:
        hung_pid, hung_start = await hung_pool.one(
            pgd.select_expr(
                pgd.func("pg_backend_pid", returns=int),
                ledger_mod._pg_backend_start_expr(),
            )
        )
        assert hung_start is not None
        expired_row = await pg_db.one(
            pgd.insert(pgdm.MigrationRecord)
            .values(
                target_schema="hung_cancel",
                version="20990101_000020",
                title="expired_hung_backend",
                migration_mode_type_id=int(pgdm.MigrationMode.VERSIONED),
                migration_status_type_id=int(pgdm.MigrationStatus.RUNNING),
                checksum=uuid4(),
                locked_by="hung:77",
                lease_expires_at=pgd.func("now", returns=datetime) - pgd.lit(timedelta(minutes=5)),
                backend_pid=int(hung_pid),
                backend_start=hung_start,
            )
            .returning(pgdm.MigrationRecord)
        )
        app_tag = ledger_mod.lease_app_name(expired_row.migration_record_id)

        async def _run_hung_tx() -> None:
            async with hung_pool.transaction() as htx:
                await htx.scalar(
                    pgd.select_expr(pgd.func("set_config", "application_name", app_tag, True))
                )
                hung_task = asyncio.create_task(
                    htx.scalar(
                        pgd.select_expr(pgd.func("pg_sleep", 10.0)).allow_unprobeable(
                            reason="simulate hung migration query on verified backend"
                        )
                    )
                )
                await asyncio.sleep(0.1)
                assert await ledger_mod.MigrationLease.reclaim(pg_db, "hung_cancel") == 1
                await hung_task

        with pytest.raises(pgd.errors.QueryCanceledError):
            await _run_hung_tx()


async def test_lease_expiry_uses_postgresql_clock_only(pg_db: TestDB) -> None:
    """All lease expiry writes and comparisons use PG now(), never client datetime.now()."""
    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    await pgdm.ensure_pgdorm_schema(pg_db)

    # 1. Static guard: zero datetime.now() in any migration exec module reading/writing leases.
    exec_dir = REPO_ROOT / "python" / "pgdorm" / "migrate" / "_exec"
    for py_path in sorted(exec_dir.glob("*.py")):
        src = py_path.read_text(encoding="utf-8")
        assert "datetime.now(" not in src, f"{py_path.name} must use PG now(), not datetime.now()"

    # 2. Verify compiled SQL uses PG now() directly (no client timestamp literal).
    reclaim_sql = pgd.compile(ledger_mod.MigrationLease.reclaim_stmt("clock_sch")).sql
    assert "lease_expires_at < now()" in reclaim_sql
    sample_lease = ledger_mod.MigrationLease(
        rec_id=1, target_schema="clock_sch", owner="clock-owner", lease_seconds=300
    )
    renew_sql = pgd.compile(sample_lease.renew_stmt()).sql
    assert "lease_expires_at = now() + $1" in renew_sql

    # 3. Live verification against PG clock: acquired lease expires ~300s after PG now()
    #    and cannot be reclaimed early, then reclaims once PG clock passes lease_expires_at.
    plan = pgdm.compile_plan((), schema="clock_sch", version="20990101_000030", title="clock_test")
    lease = await ledger_mod.MigrationLease.acquire(
        pg_db,
        plan,
        mode=MigrationModeEnum.VERSIONED,
        lease=ledger_mod.LeaseOptions(lease_seconds=300, locked_by="clock-owner"),
    )
    pg_now, rec_exp, rec_start = await pg_db.one(
        pgd.select(pgdm.MigrationRecord)
        .columns(
            pgd.func("now", returns=datetime),
            pgdm.MigrationRecord.lease_expires_at,
            pgdm.MigrationRecord.backend_start,
        )
        .where(pgdm.MigrationRecord.migration_record_id == lease.rec_id)
    )
    assert rec_exp is not None
    assert rec_start is not None
    delta_s = (rec_exp - pg_now).total_seconds()
    assert 295.0 <= delta_s <= 305.0

    with pytest.raises(pgdm.MigrationLockError, match="already holds the lease"):
        await ledger_mod.check_no_active_running(pg_db, "clock_sch")

    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=pgd.func("now", returns=datetime) - pgd.lit(timedelta(seconds=2)))
        .where(pgdm.MigrationRecord.migration_record_id == lease.rec_id)
    )
    assert await ledger_mod.MigrationLease.reclaim(pg_db, "clock_sch") == 1
    assert await ledger_mod.MigrationLease.reclaim(pg_db, "clock_sch") == 0


async def test_backfill_batches_fences_lost_or_stolen_lease_atomically(pg_db: TestDB) -> None:
    """Backfill must stop, roll back the batch, and leave failed/stolen records untouched."""
    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    backfill_mod = importlib.import_module("pgdorm.migrate._exec._backfill")
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_backfill_fence", schema="core")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [Region(code=f"BF{i}", name="PENDING") for i in range(10)],
        )
    )

    plan = pgdm.compile_plan((), schema="core", version="20990101_000040", title="bf_lease")
    lease = await ledger_mod.MigrationLease.acquire(
        pg_db,
        plan,
        mode=MigrationModeEnum.VERSIONED,
        lease=ledger_mod.LeaseOptions(lease_seconds=120, locked_by="runner-a"),
    )

    # Active lease updates one bounded batch cleanly and renews lease_expires_at in 1 RTT.
    tok = backfill_mod.ACTIVE_MIGRATION_LEASE.set(lease)
    try:
        async with pg_db.trace() as tr:
            done = await pgdm.backfill_batches(
                pg_db,
                Region,
                where=Region.name == "PENDING",
                values={"name": "DONE"},
                batch_size=3,
                max_batches=1,
            )
        assert done == 3
        assert tr.rtts == 1

        # Case 1: Record is marked FAILED -> next batch updates 0 rows, leaves lease_expires_at
        #         NULL on the FAILED row, and raises MigrationLockError.
        await lease.release(pg_db, error_detail="reclaimed by operator")
        with pytest.raises(pgdm.MigrationLockError, match="lost during backfill"):
            await pgdm.backfill_batches(
                pg_db,
                Region,
                where=Region.name == "PENDING",
                values={"name": "SHOULD_NOT_COMMIT"},
                batch_size=3,
            )
        failed_row = await pg_db.one(
            pgd.select(pgdm.MigrationRecord).where(
                pgdm.MigrationRecord.migration_record_id == lease.rec_id
            )
        )
        assert failed_row.migration_status_type_id is pgdm.MigrationStatus.FAILED
        assert failed_row.lease_expires_at is None
        pending_cnt = await pg_db.scalar(
            pgd.select(Region).columns(pgd.fn.count()).where(Region.name == "PENDING")
        )
        assert pending_cnt == 7
    finally:
        backfill_mod.ACTIVE_MIGRATION_LEASE.reset(tok)

    # Case 2: Active RUNNING lease whose locked_by belongs to another runner -> raises and writes 0.
    plan2 = pgdm.compile_plan((), schema="core", version="20990101_000041", title="bf_stolen")
    lease2 = await ledger_mod.MigrationLease.acquire(
        pg_db,
        plan2,
        mode=MigrationModeEnum.VERSIONED,
        lease=ledger_mod.LeaseOptions(lease_seconds=120, locked_by="runner-a"),
    )
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(locked_by="runner-b")
        .where(pgdm.MigrationRecord.migration_record_id == lease2.rec_id)
    )
    tok2 = backfill_mod.ACTIVE_MIGRATION_LEASE.set(lease2)
    try:
        with pytest.raises(pgdm.MigrationLockError, match="lost during backfill"):
            await pgdm.backfill_batches(
                pg_db,
                Region,
                where=Region.name == "PENDING",
                values={"name": "STOLEN_WRITE"},
                batch_size=3,
            )
        still_pending = await pg_db.scalar(
            pgd.select(Region).columns(pgd.fn.count()).where(Region.name == "PENDING")
        )
        assert still_pending == 7
    finally:
        backfill_mod.ACTIVE_MIGRATION_LEASE.reset(tok2)
        await lease2.release(pg_db, error_detail="cleanup")
