import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.migrations.schema import (
    Account,
    AccountV2,
)
from tests.test_support.dorm import Region, SpeciesType

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_invalid_concurrent_index_and_unvalidated_constraint_recovery(
    pg_db: TestDB,
) -> None:
    assert pg_db.schema is not None

    class Tag(pgd.Table, schema="public"):
        tag_id: pgd.Col[int] = pgd.pk()
        slug: pgd.Col[str]
        label: pgd.Col[str | None] = pgd.col(default=None)

    await pgdm.sync_schema(pg_db, (Tag,), title="init_tag")
    await pg_db.execute(
        pgd.insert_many(Tag, [Tag(slug="dup", label="a"), Tag(slug="dup", label="b")])
    )
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateIndex(
                table="tag",
                index=pgdm.IndexSnapshot(
                    name="idx_tag_slug_broken", columns=("slug",), unique=True
                ),
            ),
            online=True,
        )

    nn_not_valid_plan = pgdm.compile_plan(
        [pgdm.SetNotNull(table="tag", column="label", constraint_name="tag_label_not_null")],
        schema=pg_db.schema,
        online=True,
    )
    await pgdm.execute_step(pg_db, nn_not_valid_plan.steps[0])

    report = await pgdm.check_drift(pg_db, tables=(Tag,))
    assert not report.in_sync
    assert ("tag", "idx_tag_slug_broken") in report.invalid_indexes
    assert ("tag", "tag_label_not_null") in report.unvalidated_constraints

    await pg_db.execute(pgd.delete(Tag).where(Tag.tag_id == 2))

    class V2:
        class Tag(pgd.Table, schema="public"):
            tag_id: pgd.Col[int] = pgd.pk()
            slug: pgd.Col[str]
            label: pgd.Col[str]

    TagV2 = V2.Tag

    plan = await pgdm.plan_migration(pg_db, (TagV2,), title="recover")
    op_kinds = [op.op_kind for op in plan.ops]
    assert "drop_index" in op_kinds
    assert "validate_constraint" in op_kinds

    await pgdm.sync_schema(
        pg_db, (TagV2,), title="recover", policy=pgdm.MigrationPolicy(allow_drift=True)
    )
    final_drift = await pgdm.check_drift(pg_db, tables=(TagV2,))
    assert final_drift.in_sync
    assert final_drift.invalid_indexes == ()
    assert final_drift.unvalidated_constraints == ()


# ---------------------------------------------------------------------------
# Scenarios 7, 8 & 9: Volatile defaults, STORED vs VIRTUAL, type widenings, guards
# ---------------------------------------------------------------------------


async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgdm.sync_schema(pg_db, (Account,), title="init_account")

    blocker_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pgd.select(Account))
            with pytest.raises(pgdm.MigrationLockError):
                await pgdm.sync_schema(
                    pg_db,
                    (AccountV2,),
                    title="blocked",
                    policy=pgdm.MigrationPolicy(
                        lock_policy=pgdm.LockPolicy(
                            lock_timeout="50ms",
                            lock_retries=2,
                            lock_retry_delay=0.01,
                        )
                    ),
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pgd.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.25)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pgdm.sync_schema(
            pg_db,
            (AccountV2,),
            title="retried",
            policy=pgdm.MigrationPolicy(
                lock_policy=pgdm.LockPolicy(
                    lock_timeout="50ms",
                    lock_retries=5,
                    lock_retry_delay=0.08,
                )
            ),
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None
        assert rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    finally:
        await blocker_pool.close()


async def test_pgbouncer_safe_lease_lock_and_expired_lease_reclaim(pg_db: TestDB) -> None:
    assert pg_db.schema is not None
    await pgdm.sync_schema(pg_db, (Account,), title="init_account")

    # Insert an active RUNNING row directly via our typed `MigrationRecord` ORM model!
    lock_ver = pgdm.new_migration_version()
    await pg_db.execute(
        pgd.insert(pgdm.MigrationRecord).values(
            pgdm.MigrationRecord(
                target_schema=pg_db.schema,
                version=lock_ver,
                title="active",
                migration_mode_type_id=pgdm.MigrationMode.SYNC,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                locked_by="other:999",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    with pytest.raises(pgdm.MigrationLockError):
        await pgdm.sync_schema(pg_db, (AccountV2,), title="contend")

    # Expire the lease via typed ORM update -> sync_schema reclaims it cleanly!
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgdm.MigrationRecord.target_schema == pg_db.schema)
            & (pgdm.MigrationRecord.version == lock_ver)
        )
    )
    rec = await pgdm.sync_schema(pg_db, (AccountV2,), title="reclaimed")
    assert rec is not None
    assert rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED


async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pg_db.create_schema("core")
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Dup"),
                Region(code="R2", name="Dup"),
            ],
        )
    )

    fail_ver = pgdm.new_migration_version()
    m_fail = pgdm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="idx_dup_fail", columns=("name",), unique=True),
            ),
        ),
    )

    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(pg_db, [m_fail], schema="core")

    hist = await pgdm.migration_history(pg_db, schema="core")
    failed = hist[-1]
    assert failed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert failed.error_detail is not None
    steps = await pgdm.migration_steps(pg_db, migration_record_id=failed.migration_record_id)
    assert len(steps) == 2
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert steps[1].migration_status_type_id is pgdm.MigrationStatus.FAILED
    events = await pgdm.migration_events(pg_db, migration_record_id=failed.migration_record_id)
    assert any(e.migration_event_type_id is pgdm.MigrationEventType.STEP_FAIL for e in events)

    m_fixed = pgdm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(pgdm.AnalyzeTable(table="region"),),
    )
    applied = await pgdm.upgrade_schema(pg_db, [m_fixed], schema="core")
    assert len(applied) == 1
    assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED


# ---------------------------------------------------------------------------
# Scenarios 18 & 19: Mode B pgdm.Migration, RenameColumn, RunPython, checksum, baseline
# ---------------------------------------------------------------------------


async def test_ledger_queries_execute_step_and_tx_failure_recording(pg_db: TestDB) -> None:
    # Cold-schema queries before any migrations (incl. missing TypeTable introspection)
    assert pg_db.schema is not None
    assert await pgdm.migration_history(pg_db, schema="core") == []
    assert await pgdm.migration_steps(pg_db) == []
    assert await pgdm.migration_events(pg_db) == []
    empty_intro = await pgdm.introspect_schema(pg_db, "core", type_tables=(SpeciesType,))
    assert empty_intro.tables == {}

    await pg_db.create_all(Region)
    partial_intro = await pgdm.introspect_schema(pg_db, "core", type_tables=(SpeciesType,))
    assert "region" in partial_intro.tables
    assert "species_type" not in partial_intro.tables

    # Runtime ReadPool rejection on write migration function
    ro_any: Any = pg_db.read_only()
    with pytest.raises(TypeError, match="read-write"):
        await pgdm.sync_schema(ro_any, (Region,), title="bad_pool", schema="core")

    # Invalid empty version rejected upfront
    with pytest.raises(ValueError, match="non-empty `version`"):
        await pgdm.upgrade_schema(pg_db, [pgdm.Migration(version="", title="bad", ops=())])

    # execute_step handles RunPython actions directly
    ran: list[int] = []

    async def _py_step(tx: pgd.Transaction) -> None:
        val = await tx.one(pgd.select_expr(pgd.lit(7)))
        num = val[0]
        assert isinstance(num, int)
        ran.append(num)

    py_plan = pgdm.compile_plan(
        (pgdm.RunPython(name="record_seven", fn=_py_step),),
        title="py",
        schema=pg_db.schema,
    )
    await pgdm.execute_step(pg_db, py_plan.steps[0])
    assert ran == [7]

    # A failing transactional migration records a FAILED migration + FAILED step + event in _pgdm
    bad_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="boom",
        ops=(pgdm.DropColumn(table="nonexistent_table_xyz", column="x"),),
    )
    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(
            pg_db, [bad_mig], policy=pgdm.MigrationPolicy(allow_destructive=True)
        )

    hist = await pgdm.migration_history(pg_db)
    assert len(hist) == 1
    assert hist[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    steps = await pgdm.migration_steps(pg_db)
    assert any(s.migration_status_type_id is pgdm.MigrationStatus.FAILED for s in steps)
    events = await pgdm.migration_events(pg_db)
    assert any(e.migration_event_type_id is pgdm.MigrationEventType.STEP_FAIL for e in events)


async def test_tx_batch_failing_step_attribution_and_lock_error_blame(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region_attr", schema="core")
    await pg_db.execute(pgd.insert(Region).values(Region(code="AT1", name="Attribution")))

    # Step 2 (index 2 of 3) fails with PostgresError inside a single TX pipeline batch
    m_step2_fail = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="three_step_tx_fail",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="col_zero", pg_type="text", nullable=True),
            ),
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="col_one", pg_type="text", nullable=True),
            ),
            pgdm.DropColumn(table="nonexistent_tbl_attr", column="missing_col"),
        ),
    )
    with pytest.raises(pgd.errors.PostgresError) as exc_info:
        await pgdm.upgrade_schema(
            pg_db,
            [m_step2_fail],
            schema="core",
            policy=pgdm.MigrationPolicy(allow_destructive=True),
        )
    # stmt_index 0 is advisory lock, 1..3 are steps 0..2 -> step index 2 is stmt_index 3
    assert exc_info.value.stmt_index == 3

    failed = (await pgdm.migration_history(pg_db, schema="core"))[-1]
    assert failed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    steps = await pgdm.migration_steps(pg_db, migration_record_id=failed.migration_record_id)
    assert len(steps) == 1
    assert steps[0].step_index == 2
    assert steps[0].op_kind == "drop_column"
    assert steps[0].target_table == "nonexistent_tbl_attr"
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.FAILED
    events = await pgdm.migration_events(pg_db, migration_record_id=failed.migration_record_id)
    fail_events = [
        e for e in events if e.migration_event_type_id is pgdm.MigrationEventType.STEP_FAIL
    ]
    assert len(fail_events) == 1
    assert fail_events[0].step_index == 2

    # Lock timeout on step 1 (after unblocked step 0) blames step 1 in both ledger & error
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateTable(
            table=pgdm.TableSnapshot(
                name="aux_item",
                schema="core",
                columns=(
                    pgdm.ColumnSnapshot(
                        name="aux_item_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                ),
            )
        ),
        schema="core",
    )
    m_lock_step1 = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="lock_step1_blame",
        ops=(
            pgdm.AddColumn(
                table="aux_item",
                column=pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=True),
            ),
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="blocked_col", pg_type="text", nullable=True),
            ),
            pgdm.AddColumn(
                table="aux_item",
                column=pgdm.ColumnSnapshot(name="tail", pg_type="text", nullable=True),
            ),
        ),
    )
    blocker_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, search_path="core", pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pgd.select(Region))
            with pytest.raises(pgdm.MigrationLockError, match=r"region\.blocked_col"):
                await pgdm.upgrade_schema(
                    pg_db,
                    [m_lock_step1],
                    schema="core",
                    policy=pgdm.MigrationPolicy(
                        lock_policy=pgdm.LockPolicy(lock_timeout="50ms", lock_retries=1)
                    ),
                )
    finally:
        await blocker_pool.close()

    lock_failed = (await pgdm.migration_history(pg_db, schema="core"))[-1]
    lock_steps = await pgdm.migration_steps(
        pg_db, migration_record_id=lock_failed.migration_record_id
    )
    assert len(lock_steps) == 1
    assert lock_steps[0].step_index == 1
    assert lock_steps[0].target_table == "region"
    assert lock_steps[0].migration_status_type_id is pgdm.MigrationStatus.FAILED


async def test_resume_partially_failed_mixed_tx_and_concurrent_index(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region_resume", schema="core")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="RS1", name="SameName"),
                Region(code="RS2", name="SameName"),
            ],
        )
    )

    # An unrelated failed migration version after the latest APPLIED must not interfere
    m_unrelated_fail = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="unrelated_failed_attempt",
        ops=(pgdm.DropColumn(table="nonexistent_region_other", column="x"),),
    )
    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(
            pg_db,
            [m_unrelated_fail],
            schema="core",
            policy=pgdm.MigrationPolicy(allow_destructive=True),
        )

    m_mixed = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="mixed_add_col_and_uq_idx",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="resume_col", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(
                    name="ix_region_resume_uq", columns=("name",), unique=True
                ),
            ),
        ),
    )

    # Attempt 1: TX AddColumn succeeds, non-TX CREATE UNIQUE INDEX CONCURRENTLY fails on duplicates
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, [m_mixed], schema="core")

    # Deduplicate and resume the exact same migration without editing ops
    await pg_db.execute(pgd.update(Region).set(name="UniqueName").where(Region.code == "RS2"))
    resumed = await pgdm.upgrade_schema(pg_db, [m_mixed], schema="core")
    assert len(resumed) == 1
    assert resumed[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED

    steps = await pgdm.migration_steps(pg_db, migration_record_id=resumed[0].migration_record_id)
    assert [(s.step_index, s.migration_status_type_id, s.duration_ms) for s in steps] == [
        (0, pgdm.MigrationStatus.APPLIED, 0),
        (1, pgdm.MigrationStatus.APPLIED, steps[1].duration_ms),
    ]
    events = await pgdm.migration_events(pg_db, migration_record_id=resumed[0].migration_record_id)
    assert [e.migration_event_type_id for e in events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_SKIP,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]
    snap = await pgdm.introspect_schema(pg_db, "core")
    assert "resume_col" in snap.tables["region"].column_map()
    assert any(i.name == "ix_region_resume_uq" and i.valid for i in snap.tables["region"].indexes)

    # A subsequent migration ignores FAILED attempts older than the latest APPLIED record
    m_after = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="post_resume_analyze",
        ops=(pgdm.AnalyzeTable(table="region"),),
    )
    after_applied = await pgdm.upgrade_schema(pg_db, [m_mixed, m_after], schema="core")
    assert [r.version for r in after_applied] == [m_after.version]


async def test_resume_with_snapshot_hashes_and_multi_attempt_cumulative_skip(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region_cumul", schema="core")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="CM1", name="DupA", parent_region_id=1),
                Region(code="CM2", name="DupA", parent_region_id=1),
            ],
        )
    )
    snap_before = await pgdm.introspect_schema(pg_db, "core")
    # Build expected target snapshot hash by adding the column + both unique indexes
    reg_before = snap_before.tables["region"]
    reg_after = replace(
        reg_before,
        columns=(
            *reg_before.columns,
            pgdm.ColumnSnapshot(name="tier_tag", pg_type="text", nullable=True),
        ),
        indexes=(
            *reg_before.indexes,
            pgdm.IndexSnapshot(name="ix_region_name_cumul_uq", columns=("name",), unique=True),
            pgdm.IndexSnapshot(
                name="ix_region_parent_cumul_uq", columns=("parent_region_id",), unique=True
            ),
        ),
    )
    snap_after = replace(snap_before, tables={**snap_before.tables, "region": reg_after})

    m_cumul = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="cumulative_resume_with_hashes",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="tier_tag", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(
                    name="ix_region_name_cumul_uq", columns=("name",), unique=True
                ),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(
                    name="ix_region_parent_cumul_uq", columns=("parent_region_id",), unique=True
                ),
            ),
        ),
        before_snapshot_hash=snap_before.canonical_hash(),
        after_snapshot_hash=snap_after.canonical_hash(),
    )

    # Attempt 1: step 0 (AddColumn) commits, step 1 (unique on name) fails
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, [m_cumul], schema="core")

    # Fix name duplicates; Attempt 2 bypasses before_snapshot_hash, skips step 0, applies step 1,
    # and fails on step 2 (unique on parent_region_id)
    await pg_db.execute(pgd.update(Region).set(name="UniqueA").where(Region.code == "CM2"))
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, [m_cumul], schema="core")

    # Seed an unrelated FAILED attempt in another schema so failed-attempt lookup exercises
    # both target_schema != $1 and migration_record_id <= min_applied_id branches.
    async def _fail_step(_tx: pgd.Transaction) -> None:
        raise RuntimeError("intentional failure")

    await pg_db.create_schema("other_mig", if_not_exists=True)
    with pytest.raises(RuntimeError, match="intentional failure"):
        await pgdm.upgrade_schema(
            pg_db,
            [
                pgdm.Migration(
                    version=pgdm.new_migration_version(),
                    title="other_schema_fail",
                    ops=(pgdm.RunPython(name="boom", fn=_fail_step),),
                )
            ],
            schema="other_mig",
        )
    # Fix parent_region_id duplicates; Attempt 3 skips steps 0 & 1, applies step 2, and verifies
    # after_snapshot_hash on completion!
    await pg_db.execute(pgd.update(Region).set(parent_region_id=None).where(Region.code == "CM2"))
    done = await pgdm.upgrade_schema(pg_db, [m_cumul], schema="core")
    assert len(done) == 1
    assert done[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert done[0].after_snapshot_hash == snap_after.canonical_hash()

    final_events = await pgdm.migration_events(
        pg_db, migration_record_id=done[0].migration_record_id
    )
    assert [e.migration_event_type_id for e in final_events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_SKIP,
        pgdm.MigrationEventType.STEP_SKIP,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]
    # Trigger one more failed-attempt lookup now that prior FAILED rows precede min_applied_id
    # and another FAILED version exists in the same schema after min_applied_id.
    m_post_fail = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="post_applied_fail_lookup",
        ops=(pgdm.RunPython(name="boom_post", fn=_fail_step),),
    )
    m_post_other = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="post_applied_other_ver",
        ops=(pgdm.RunPython(name="boom_other", fn=_fail_step),),
    )
    with pytest.raises(RuntimeError, match="intentional failure"):
        await pgdm.upgrade_schema(pg_db, [m_cumul, m_post_fail], schema="core")
    with pytest.raises(RuntimeError, match="intentional failure"):
        await pgdm.upgrade_schema(pg_db, [m_cumul, m_post_other], schema="core")
