import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._exec as pgm_exec
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.migrations.schema import (
    Account,
    OrderStatusType,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_invalid_concurrent_index_and_unvalidated_constraint_recovery(
    pg_db: TestDB,
) -> None:
    class Tag(pg.Table, schema="public"):
        tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str]
        label: pg.Col[str | None] = pg.col(default=None)

    await pgm.sync_schema(pg_db, (Tag,), title="init_tag")
    await pg_db.execute(
        pg.insert_many(Tag, [Tag(slug="dup", label="a"), Tag(slug="dup", label="b")])
    )
    with pytest.raises(pg.UniqueViolationError):
        await pgm.apply_ddl(
            pg_db,
            pgm.CreateIndex(
                table="tag",
                index=pgm.IndexSnapshot(name="idx_tag_slug_broken", columns=("slug",), unique=True),
            ),
            online=True,
        )

    nn_not_valid_plan = pgm.compile_plan(
        [pgm.SetNotNull(table="tag", column="label", constraint_name="tag_label_not_null")],
        schema=pg_db.schema,
        online=True,
    )
    await pgm.execute_step(pg_db, nn_not_valid_plan.steps[0])

    report = await pgm.check_drift(pg_db, tables=(Tag,))
    assert not report.in_sync
    assert ("tag", "idx_tag_slug_broken") in report.invalid_indexes
    assert ("tag", "tag_label_not_null") in report.unvalidated_constraints

    await pg_db.execute(pg.delete(Tag).where(Tag.tag_id == 2))

    class V2:
        class Tag(pg.Table, schema="public"):
            tag_id: pg.Col[int] = pg.pk(default=pg.identity())
            slug: pg.Col[str]
            label: pg.Col[str]

    TagV2 = V2.Tag

    plan = await pgm.plan_migration(pg_db, (TagV2,), title="recover")
    op_kinds = [op.op_kind for op in plan.ops]
    assert "drop_index" in op_kinds
    assert "validate_constraint" in op_kinds

    await pgm.sync_schema(pg_db, (TagV2,), title="recover", allow_drift=True)
    final_drift = await pgm.check_drift(pg_db, tables=(TagV2,))
    assert final_drift.in_sync
    assert final_drift.invalid_indexes == ()
    assert final_drift.unvalidated_constraints == ()


# ---------------------------------------------------------------------------
# Scenarios 7, 8 & 9: Volatile defaults, STORED vs VIRTUAL, type widenings, guards
# ---------------------------------------------------------------------------


async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")

    class _VAdd:
        class Account(pg.Table, schema="public"):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            bio: pg.Col[str | None] = pg.col(default=None)

    AccountAdd = _VAdd.Account

    blocker_pool = await pg.Pool.connect(
        pg_db.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            with pytest.raises(pgm.MigrationLockError):
                await pgm.sync_schema(
                    pg_db,
                    (AccountAdd,),
                    title="blocked",
                    lock_timeout="50ms",
                    lock_retries=2,
                    lock_retry_delay=0.01,
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pg.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.25)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pgm.sync_schema(
            pg_db,
            (AccountAdd,),
            title="retried",
            lock_timeout="50ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None
        assert rec.migration_status_type_id is pgm.MigrationStatus.APPLIED
    finally:
        await blocker_pool.close()


async def test_pgbouncer_safe_lease_lock_and_expired_lease_reclaim(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")

    # Insert an active RUNNING row directly via our typed `MigrationRecord` ORM model!
    lock_ver = pgm.new_migration_version()
    await pg_db.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=pg_db.schema,
                version=lock_ver,
                title="active",
                migration_mode_type_id=pgm.MigrationMode.SYNC,
                migration_status_type_id=pgm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                ops_json=[],
                schema_snapshot={},
                locked_by="other:999",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    class _VNext:
        class Account(pg.Table, schema="public"):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            extra: pg.Col[str | None] = pg.col(default=None)

    AccountNext = _VNext.Account

    with pytest.raises(pgm.MigrationLockError):
        await pgm.sync_schema(pg_db, (AccountNext,), title="contend")

    # Expire the lease via typed ORM update -> sync_schema reclaims it cleanly!
    await pg_db.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == pg_db.schema)
            & (pgm.MigrationRecord.version == lock_ver)
        )
    )
    rec = await pgm.sync_schema(pg_db, (AccountNext,), title="reclaimed")
    assert rec is not None
    assert rec.migration_status_type_id is pgm.MigrationStatus.APPLIED


async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")
    await pg_db.execute(
        pg.insert_many(
            Account,
            [
                Account(email="dup1@example.com", full_name="Dup"),
                Account(email="dup2@example.com", full_name="Dup"),
            ],
        )
    )

    fail_ver = pgm.new_migration_version()
    m_fail = pgm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgm.CreateIndex(
                table="account",
                index=pgm.IndexSnapshot(name="idx_dup_fail", columns=("full_name",), unique=True),
            ),
        ),
    )

    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [m_fail])

    hist = await pgm.migration_history(pg_db)
    failed = hist[-1]
    assert failed.migration_status_type_id is pgm.MigrationStatus.FAILED
    assert failed.error_detail is not None
    steps = await pgm.migration_steps(pg_db, migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].migration_status_type_id is pgm.MigrationStatus.APPLIED
    assert steps[1].migration_status_type_id is pgm.MigrationStatus.FAILED
    events = await pgm.migration_events(pg_db, migration_id=failed.migration_id)
    assert any(e.migration_event_type_id is pgm_exec.MigrationEventType.STEP_FAIL for e in events)

    m_fixed = pgm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(pgm.AnalyzeTable(table="account"),),
    )
    applied = await pgm.upgrade_schema(pg_db, [m_fixed])
    assert len(applied) == 1
    assert applied[0].migration_status_type_id is pgm.MigrationStatus.APPLIED


# ---------------------------------------------------------------------------
# Scenarios 18 & 19: Mode B pgm.Migration, RenameColumn, RunPython, checksum, baseline
# ---------------------------------------------------------------------------


async def test_ledger_queries_execute_step_and_tx_failure_recording(pg_db: TestDB) -> None:
    # Cold-schema queries before any migrations (incl. missing TypeTable introspection)
    assert await pgm.migration_history(pg_db) == []
    assert await pgm.migration_steps(pg_db) == []
    assert await pgm.migration_events(pg_db) == []
    empty_intro = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(OrderStatusType,))
    assert empty_intro.tables == {}

    await pg_db.create_all(Account)
    partial_intro = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(OrderStatusType,))
    assert "account" in partial_intro.tables
    assert "order_status" not in partial_intro.tables

    # Runtime ReadPool rejection on write migration function
    ro_any: Any = pg_db.read_only()
    with pytest.raises(TypeError, match="read-write"):
        await pgm.sync_schema(ro_any, (Account,), title="bad_pool")

    # Invalid empty version rejected upfront
    with pytest.raises(ValueError, match="non-empty `version`"):
        await pgm.upgrade_schema(pg_db, [pgm.Migration(version="", title="bad", ops=())])

    # execute_step handles RunPython actions directly
    ran: list[int] = []

    async def _py_step(tx: pg.Transaction) -> None:
        val = await tx.one(pg.select_expr(pg.lit(7)))
        num = val[0]
        assert isinstance(num, int)
        ran.append(num)

    py_plan = pgm.compile_plan(
        (pgm.RunPython(name="record_seven", fn=_py_step),),
        title="py",
        schema=pg_db.schema,
    )
    await pgm.execute_step(pg_db, py_plan.steps[0])
    assert ran == [7]

    # A failing transactional migration records a FAILED migration + FAILED step + event in _pgdorm
    bad_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="boom",
        ops=(pgm.DropColumn(table="nonexistent_table_xyz", column="x"),),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [bad_mig], allow_destructive=True)

    hist = await pgm.migration_history(pg_db)
    assert len(hist) == 1
    assert hist[0].migration_status_type_id is pgm.MigrationStatus.FAILED
    steps = await pgm.migration_steps(pg_db)
    assert any(s.migration_status_type_id is pgm.MigrationStatus.FAILED for s in steps)
    events = await pgm.migration_events(pg_db)
    assert any(e.migration_event_type_id is pgm_exec.MigrationEventType.STEP_FAIL for e in events)
