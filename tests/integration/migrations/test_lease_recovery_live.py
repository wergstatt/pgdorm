"""Live PostgreSQL integration tests for SIGKILL crash recovery and lease safety."""

import asyncio
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import IsolationLevel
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
