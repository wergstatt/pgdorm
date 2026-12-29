"""Live PostgreSQL tests for lease release on cancellation, timeout, and finalization errors."""

import asyncio
import importlib
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_timeout_during_non_tx_step_releases_lease_and_logs_step_failure(
    pg_db: TestDB,
) -> None:
    """Timeout records FAILED step and releases lease so the next run starts immediately."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_timeout", schema="core")

    started = asyncio.Event()
    should_block = True

    async def _slow_non_tx(_pool: pgd.Pool) -> None:
        started.set()
        if should_block:
            await asyncio.sleep(30.0)

    mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="slow_non_tx_timeout",
        ops=(pgdm.RunPython(name="slow_non_tx", fn=_slow_non_tx, atomic=False),),
    )

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(pgdm.upgrade_schema(pg_db, (mig,), schema="core"), timeout=0.15)

    assert started.is_set()
    hist = await pgdm.migration_history(pg_db, schema="core")
    failed = [r for r in hist if r.version == mig.version]
    assert len(failed) == 1
    assert failed[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert failed[0].locked_by is None
    assert failed[0].lease_expires_at is None
    assert failed[0].error_detail == "CancelledError"

    steps = await pgdm.migration_steps(pg_db, migration_record_id=failed[0].migration_record_id)
    assert len(steps) == 1
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert steps[0].error_detail == "CancelledError"

    # Next run starts immediately without waiting for lease expiry.
    should_block = False
    applied = await pgdm.upgrade_schema(pg_db, (mig,), schema="core")
    assert [r.version for r in applied] == [mig.version]


async def test_cancelled_task_and_double_cancellation_during_release_do_not_leak_lease(
    pg_db: TestDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling a migration task (even twice during release) still transitions lease to FAILED."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_cancel", schema="core")

    step_entered = asyncio.Event()
    release_entered = asyncio.Event()
    allow_release = asyncio.Event()
    should_block = True

    async def _slow_tx(_tx: pgd.Transaction) -> None:
        step_entered.set()
        if should_block:
            await asyncio.sleep(30.0)

    mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="slow_tx_double_cancel",
        ops=(pgdm.RunPython(name="slow_tx", fn=_slow_tx, atomic=True),),
    )

    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    orig_release = ledger_mod.MigrationLease.release

    async def _delayed_fail_release(
        self: Any,
        pool: pgd.Pool,
        *,
        after_snapshot_hash: str | None = None,
        error_detail: str | None = None,
        duration_ms: int | None = None,
        detail: str | None = None,
    ) -> Any:
        if error_detail is not None:
            release_entered.set()
            await allow_release.wait()
        return await orig_release(
            self,
            pool,
            after_snapshot_hash=after_snapshot_hash,
            error_detail=error_detail,
            duration_ms=duration_ms,
            detail=detail,
        )

    monkeypatch.setattr(ledger_mod.MigrationLease, "release", _delayed_fail_release)

    task = asyncio.create_task(pgdm.upgrade_schema(pg_db, (mig,), schema="core"))
    await asyncio.wait_for(step_entered.wait(), timeout=5.0)
    task.cancel()
    await asyncio.wait_for(release_entered.wait(), timeout=5.0)
    # Trigger a second cancellation while lease.release() is in flight.
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()
    allow_release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    hist = await pgdm.migration_history(pg_db, schema="core")
    failed = [r for r in hist if r.version == mig.version]
    assert len(failed) == 1
    assert failed[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert failed[0].locked_by is None
    assert failed[0].lease_expires_at is None
    assert failed[0].error_detail == "CancelledError"

    # Immediate re-run succeeds without MigrationLockError.
    should_block = False
    applied = await pgdm.upgrade_schema(pg_db, (mig,), schema="core")
    assert [r.version for r in applied] == [mig.version]


async def test_final_comparison_error_releases_lease_and_allows_immediate_retry(
    pg_db: TestDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected error during `_finalize_after_hash` releases the lease immediately."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_final_err", schema="core")

    runner_mod = importlib.import_module("pgdorm.migrate._exec._runner")
    orig_introspect = runner_mod.introspect_schemas
    fail_once = True

    async def _flaky_introspect(*args: Any, **kwargs: Any) -> Any:
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise OSError("simulated network drop during final schema comparison")
        return await orig_introspect(*args, **kwargs)

    monkeypatch.setattr(runner_mod, "introspect_schemas", _flaky_introspect)

    mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="analyze_after_hash_err",
        ops=(pgdm.AnalyzeTable(table="core.region"),),
    )

    with pytest.raises(OSError, match="simulated network drop"):
        await pgdm.upgrade_schema(pg_db, (mig,), schema="core")

    hist = await pgdm.migration_history(pg_db, schema="core")
    failed = [r for r in hist if r.version == mig.version]
    assert len(failed) == 1
    assert failed[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert failed[0].locked_by is None
    assert failed[0].lease_expires_at is None
    assert "simulated network drop" in (failed[0].error_detail or "")

    # Next run starts immediately and succeeds.
    applied = await pgdm.upgrade_schema(pg_db, (mig,), schema="core")
    assert [r.version for r in applied] == [mig.version]


async def test_release_timeout_bounds_cancellation_cleanup(
    pg_db: TestDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hung lease release during cancellation times out cleanly instead of blocking forever."""
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_rel_timeout", schema="core")

    runner_mod = importlib.import_module("pgdorm.migrate._exec._runner")
    ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
    monkeypatch.setattr(runner_mod, "_LEASE_RELEASE_TIMEOUT_SECONDS", 0.05)

    step_entered = asyncio.Event()

    async def _slow_step(_tx: pgd.Transaction) -> None:
        step_entered.set()
        await asyncio.sleep(30.0)

    async def _hung_release(self: object, *args: object, **kwargs: object) -> None:
        del self, args, kwargs
        await asyncio.sleep(30.0)

    monkeypatch.setattr(ledger_mod.MigrationLease, "release", _hung_release)

    mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="hung_release_timeout",
        ops=(pgdm.RunPython(name="slow_step", fn=_slow_step, atomic=True),),
    )
    task = asyncio.create_task(pgdm.upgrade_schema(pg_db, (mig,), schema="core"))
    await asyncio.wait_for(step_entered.wait(), timeout=5.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2.0)
