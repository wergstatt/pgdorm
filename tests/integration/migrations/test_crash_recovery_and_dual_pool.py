"""Live PG + PgBouncer integration tests for crash recovery and DualPool migrations."""

import asyncio
import contextlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.runtime import DualPool
from pgdorm.testing import PgContainerInfo, SqlCoverageConfig, SqlCoverageRecorder, TestDB
from tests.test_support.dorm import Dormitory, Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_stale_running_lease_recovery_via_migration_app(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    m_add_col = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_region_summary",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="summary", pg_type="text", nullable=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_add_col,))
    init_rec = await app.sync(pg_db, title="init_region")
    assert init_rec is not None
    assert type(init_rec).__name__ == "MigrationRecord"
    assert repr(init_rec).startswith("MigrationRecord(")

    stale_ver = pgdm.new_migration_version()
    stale_row = await pg_db.one(
        pgd.insert(pgdm.MigrationRecord)
        .values(
            pgdm.MigrationRecord(
                target_schema="core",
                version=stale_ver,
                title="crashed_runner",
                migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=7),
                locked_by="crashed-pod:42",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        .returning(pgdm.MigrationRecord)
    )

    # An unexpired RUNNING lease blocks MigrationApp.upgrade().
    with pytest.raises(pgdm.MigrationLockError):
        await app.upgrade(pg_db)

    # Once the lease expires, MigrationApp.upgrade() atomically marks it FAILED and applies cleanly.
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=10))
        .where(pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id)
    )

    applied = await app.upgrade(pg_db)
    assert len(applied) == 1
    fresh = applied[0]
    assert fresh.version == m_add_col.version
    assert fresh.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert fresh.locked_by is None
    assert fresh.lease_expires_at is None

    reclaimed = await pg_db.one(
        pgd.select(pgdm.MigrationRecord).where(
            pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id
        )
    )
    assert reclaimed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert reclaimed.finished_at is not None
    assert reclaimed.error_detail == "Migration lease expired and was reclaimed"

    steps = await pgdm.migration_steps(pg_db, migration_record_id=fresh.migration_record_id)
    events = await pgdm.migration_events(pg_db, migration_record_id=fresh.migration_record_id)
    assert len(steps) == 1
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert [e.migration_event_type_id for e in events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]

    live_snap = await pgdm.introspect_schema(pg_db, "core")
    assert "summary" in live_snap.tables["region"].column_map()


async def test_interrupted_concurrent_index_invalid_recovery(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    idx_name = "ix_region_name_uq"
    m_unique_idx = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_unique_region_name",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_unique_idx,))
    await app.sync(pg_db, title="init_region")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Savanna"),
                Region(code="R2", name="Savanna"),
            ],
        )
    )

    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        # Step 1: CREATE UNIQUE INDEX CONCURRENTLY fails on duplicates -> leaves an INVALID index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await app.upgrade(pg_db)

        drift = await app.check_drift(pg_db)
        assert not drift.in_sync
        assert ("region", idx_name) in drift.invalid_indexes

        with pytest.raises(pgdm.DriftError) as drift_exc:
            await app.sync(pg_db, title="blocked_by_invalid_index")
        assert ("region", idx_name) in drift_exc.value.report.invalid_indexes

        # Step 2: deduplicate data and retry MigrationApp.upgrade() -> drops INVALID and rebuilds!
        await pg_db.execute(pgd.update(Region).set(name="Highlands").where(Region.code == "R2"))
        applied = await app.upgrade(pg_db)
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED

        indisvalid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert indisvalid is True
        assert (await app.check_drift(pg_db)).invalid_indexes == ()

        # Uniqueness is genuinely enforced by the rebuilt valid index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pg_db.execute(pgd.insert(Region).values(Region(code="R3", name="Savanna")))

        # Step 3: re-applying CreateIndex on an already-VALID index is an idempotent no-op.
        await pgdm.apply_ddl(pg_db, *m_unique_idx.ops, schema="core", online=True)
        still_valid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert still_valid is True

        # Step 4: Mode A sync(allow_drift=True) also cleans up a leftover INVALID index.
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R4", name="Basin", parent_region_id=1))
        )
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R5", name="Delta", parent_region_id=1))
        )
        broken_parent_idx = "ix_region_parent_broken"
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pgdm.apply_ddl(
                pg_db,
                pgdm.CreateIndex(
                    table="region",
                    index=pgdm.IndexSnapshot(
                        name=broken_parent_idx, columns=("parent_region_id",), unique=True
                    ),
                ),
                schema="core",
                online=True,
            )
        assert ("region", broken_parent_idx) in (await app.check_drift(pg_db)).invalid_indexes

        sync_rec = await app.sync(
            pg_db, title="recover_invalid_via_sync", policy=pgdm.MigrationPolicy(allow_drift=True)
        )
        assert sync_rec is not None
        assert sync_rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED
        final_drift = await app.check_drift(pg_db)
        assert final_drift.in_sync
        assert final_drift.invalid_indexes == ()

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()


async def test_dual_pool_concurrent_migrations_and_tx_app_queries(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    db_name = pg_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else pg_db.dsn
    )

    m_evolve = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="dual_pool_online_ddl",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="climate_zone", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_climate_zone", columns=("climate_zone",)),
            ),
            pgdm.CreateIndex(
                table="dormitory",
                index=pgdm.IndexSnapshot(name="ix_dormitory_opened_on", columns=("opened_on",)),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region, Dormitory), migrations=(m_evolve,))

    async with await DualPool.connect(
        pg_db.dsn,
        direct_dsn,
        tx_max_size=4,
        direct_max_size=2,
    ) as dual:
        assert dual.tx.pool_mode is pgd.enums.PoolMode.TRANSACTION
        assert dual.direct.pool_mode is pgd.enums.PoolMode.DIRECT

        await dual.direct.create_schema("core", if_not_exists=True)
        init_rec = await app.sync(dual.direct, title="init_dual_dorm")
        assert init_rec is not None

        reg = await dual.tx.one(
            pgd.insert(Region).values(Region(code="DUAL", name="Dual Savanna")).returning(Region)
        )

        ddl_done = asyncio.Event()

        async def _run_admin_migrations() -> list[pgdm.MigrationRecord]:
            try:
                return await app.upgrade(dual.direct)
            finally:
                ddl_done.set()

        async def _run_tx_app_traffic() -> int:
            iterations = 0
            while not ddl_done.is_set() or iterations < 5:
                iterations += 1
                async with dual.tx.transaction() as tx:
                    await tx.execute(
                        pgd.insert(Dormitory).values(
                            Dormitory(
                                region_id=reg.region_id,
                                code=f"DORM-{iterations}",
                                name=f"Hall {iterations}",
                                city="Nairobi",
                                country="KE",
                                timezone="Africa/Nairobi",
                                opened_on=date(2026, 1, 1),
                            )
                        )
                    )
                    cnt = await tx.scalar(
                        pgd.select(Dormitory)
                        .columns(pgd.fn.count())
                        .where(Dormitory.region_id == reg.region_id)
                    )
                    assert cnt == iterations
                async with dual.tx.pipeline() as pipe:
                    h_reg = pipe.add(pgd.select(Region).where(Region.code == "DUAL"))
                    h_cnt = pipe.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
                assert h_reg.one().name == "Dual Savanna"
                assert h_cnt.scalar() == iterations
                if iterations >= 25:
                    break
            return iterations

        applied, tx_iters = await asyncio.gather(_run_admin_migrations(), _run_tx_app_traffic())
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
        assert tx_iters >= 5

        stats = dual.stats()
        assert stats.tx.queries_executed > 0
        assert stats.direct.queries_executed > 0

        hist = await pgdm.migration_history(dual.direct, schema="core")
        assert [r.title for r in hist] == ["init_dual_dorm", "dual_pool_online_ddl"]

        snap = await pgdm.introspect_schema(dual.direct, "core")
        assert "climate_zone" in snap.tables["region"].column_map()
        assert {i.name for i in snap.tables["region"].indexes if i.valid} >= {
            "ix_region_climate_zone"
        }
        assert {i.name for i in snap.tables["dormitory"].indexes if i.valid} >= {
            "ix_dormitory_opened_on"
        }

        total_dorms = await dual.tx.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
        assert total_dorms == tx_iters


async def _reset_core_with_region(pg_db: TestDB) -> None:
    await pgdm.apply_ddl(pg_db, pgdm.DropSchema(schema="core", cascade=True, if_exists=True))
    await pgdm.ensure_pgdorm_schema(pg_db)
    await pg_db.execute(
        pgd.delete(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
    )
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_core_region", schema="core")


def _audit_table_snapshot() -> pgdm.TableSnapshot:
    return pgdm.TableSnapshot(
        schema="core",
        name="region_audit",
        columns=(
            pgdm.ColumnSnapshot(
                name="region_audit_id",
                pg_type="bigint",
                nullable=False,
                identity=True,
            ),
            pgdm.ColumnSnapshot(name="region_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="note", pg_type="text", nullable=False),
        ),
        primary_key_columns=("region_audit_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_region_audit_region",
                columns=("region_id",),
                ref_schema="core",
                ref_table="region",
                ref_columns=("region_id",),
            ),
        ),
    )


async def test_retry_preserves_hoisted_order_when_each_step_fails_once(pg_db: TestDB) -> None:
    audit_tbl = _audit_table_snapshot()
    idx_name = "ix_region_name_hoist_uq"
    should_fail_py = False
    py_calls: list[str] = []

    async def _check_hook(_tx: pgd.Transaction) -> None:
        py_calls.append("hook")
        if should_fail_py:
            raise RuntimeError("transient python step failure")

    # 1. Clean installation baseline to capture exact expected schema and snapshot hashes.
    await _reset_core_with_region(pg_db)
    snap_before = await pgdm.introspect_schema(pg_db, "core")
    base_ops = (
        pgdm.CreateIndex(
            table="region",
            index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
        ),
        pgdm.CreateTable(table=audit_tbl),
        pgdm.RunPython(name="check_hook", fn=_check_hook),
    )
    clean_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="index_table_python_hoist",
        ops=base_ops,
        before_snapshot_hash=snap_before.canonical_hash(),
    )
    dry = await pgdm.plan_upgrade(pg_db, [clean_mig], schema="core")
    assert [step.op_kind for grp in dry.migrations[0].groups for step in grp.steps] == [
        "create_table",
        "run_python",
        "create_index",
    ]
    await pgdm.upgrade_schema(pg_db, [clean_mig], schema="core")
    clean_snap = await pgdm.introspect_schema(pg_db, "core")
    mig = replace(clean_mig, after_snapshot_hash=clean_snap.canonical_hash())

    # 2. Fail each hoisted step once in turn (0=create_table, 1=run_python, 2=create_index),
    #    re-run upgrade, and assert exact schema parity + active unique index enforcement.
    for fail_step in (0, 1, 2):
        await _reset_core_with_region(pg_db)
        py_calls.clear()
        should_fail_py = fail_step == 1
        second_name = "DupRegion" if fail_step == 2 else "Highlands"
        await pg_db.execute(
            pgd.insert_many(
                Region,
                [
                    Region(code="H1", name="DupRegion"),
                    Region(code="H2", name=second_name),
                ],
            )
        )
        if fail_step == 0:
            fast_lock = pgdm.MigrationPolicy(
                lock_policy=pgdm.LockPolicy(lock_timeout="100ms", lock_retries=1)
            )
            with contextlib.suppress(StopAsyncIteration):
                async with pg_db.transaction() as blocker:
                    await blocker.one(
                        pgd.select_expr(
                            pgd.func(
                                "pg_advisory_xact_lock", pgd.func("hashtext", "pgdorm:ddl:core")
                            )
                        ).allow_unprobeable(reason="hold migration DDL advisory lock in test")
                    )
                    with pytest.raises(pgdm.MigrationLockError):
                        await pgdm.upgrade_schema(pg_db, [mig], schema="core", policy=fast_lock)
                    raise StopAsyncIteration
        elif fail_step == 1:
            with pytest.raises(RuntimeError, match="transient python step failure"):
                await pgdm.upgrade_schema(pg_db, [mig], schema="core")
            should_fail_py = False
        else:
            with pytest.raises(pgd.errors.UniqueViolationError):
                await pgdm.upgrade_schema(pg_db, [mig], schema="core")
            await pg_db.execute(pgd.update(Region).set(name="Highlands").where(Region.code == "H2"))

        resumed = await pgdm.upgrade_schema(pg_db, [mig], schema="core")
        assert len(resumed) == 1
        assert resumed[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
        assert resumed[0].after_snapshot_hash == clean_snap.canonical_hash()

        live_snap = await pgdm.introspect_schema(pg_db, "core")
        assert live_snap.canonical_hash() == clean_snap.canonical_hash()
        assert pgdm.diff_snapshots(live_snap, clean_snap) == ()
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pg_db.execute(pgd.insert(Region).values(Region(code="H3", name="DupRegion")))
        if fail_step == 2:
            assert len(py_calls) == 1


async def test_retry_create_index_and_set_not_null_matches_clean(pg_db: TestDB) -> None:
    idx_name = "ix_region_name_snn_uq"
    ops = (
        pgdm.CreateIndex(
            table="region",
            index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
        ),
        pgdm.SetNotNull(table="region", column="parent_region_id"),
    )

    await _reset_core_with_region(pg_db)
    snap_before = await pgdm.introspect_schema(pg_db, "core")
    clean_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="create_index_and_set_not_null",
        ops=ops,
        before_snapshot_hash=snap_before.canonical_hash(),
    )
    await pgdm.upgrade_schema(pg_db, [clean_mig], schema="core")
    clean_snap = await pgdm.introspect_schema(pg_db, "core")
    mig = replace(clean_mig, after_snapshot_hash=clean_snap.canonical_hash())

    await _reset_core_with_region(pg_db)
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="S1", name="SameName", parent_region_id=1),
                Region(code="S2", name="SameName", parent_region_id=None),
            ],
        )
    )

    # Attempt 1: ADD CONSTRAINT NOT NULL NOT VALID commits; VALIDATE CONSTRAINT fails on NULL.
    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(pg_db, [mig], schema="core")

    # Fix NULL; Attempt 2 skips ADD CONSTRAINT, validates NOT NULL, fails CREATE UNIQUE INDEX.
    await pg_db.execute(pgd.update(Region).set(parent_region_id=1).where(Region.code == "S2"))
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, [mig], schema="core")

    # Fix duplicate name; Attempt 3 skips both NOT NULL steps, creates valid index, verifies hash.
    await pg_db.execute(pgd.update(Region).set(name="OtherName").where(Region.code == "S2"))
    applied = await pgdm.upgrade_schema(pg_db, [mig], schema="core")
    assert len(applied) == 1
    assert applied[0].after_snapshot_hash == clean_snap.canonical_hash()
    live_snn = await pgdm.introspect_schema(pg_db, "core")
    assert live_snn.canonical_hash() == clean_snap.canonical_hash()
    assert pgdm.diff_snapshots(live_snn, clean_snap) == ()
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="S3", name="SameName", parent_region_id=1))
        )


async def test_step_identity_skip_resists_reordering_and_duplicate_run_python(
    pg_db: TestDB,
) -> None:
    await _reset_core_with_region(pg_db)
    audit_tbl = _audit_table_snapshot()
    idx_name = "ix_region_name_identity_uq"

    # Part A: A prior FAILED attempt that recorded an unrelated step at index 0 must NOT cause
    #         a different step at index 0 to be skipped; only matching step identity skips.
    mig_reorder = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="identity_reorder_guard",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
            ),
            pgdm.CreateTable(table=audit_tbl),
        ),
    )
    compiled = pgdm.compile_plan(
        mig_reorder.ops,
        schema="core",
        version=mig_reorder.version,
        title=mig_reorder.title,
        online=True,
    )
    create_tbl_step = next(s for s in compiled.steps if s.op_kind == "create_table")
    # Apply create_table out-of-band, then seed a prior FAILED ledger record where create_table
    # had a different step_index (99) and an unrelated analyze_table occupied step_index 0.
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=audit_tbl), schema="core")
    prior_fail = await pg_db.one(
        pgd.insert(pgdm.MigrationRecord)
        .values(
            pgdm.MigrationRecord(
                target_schema="core",
                version=mig_reorder.version,
                title=mig_reorder.title,
                migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
                migration_status_type_id=pgdm.MigrationStatus.FAILED,
                checksum=mig_reorder.checksum,
                error_detail="simulated old ordering failure",
            )
        )
        .returning(pgdm.MigrationRecord)
    )
    await pg_db.execute(
        pgd.insert_many(
            pgdm.MigrationStepRecord,
            [
                pgdm.MigrationStepRecord(
                    migration_record_id=prior_fail.migration_record_id,
                    step_index=0,
                    op_kind="analyze_table",
                    target_table="core.region",
                    sql_text='ANALYZE "core"."region"',
                    lock_mode_type_id=int(pgdm.LockMode.NONE),
                    hazard_level_type_id=int(pgdm.HazardLevel.SAFE),
                    transactional=True,
                    migration_status_type_id=pgdm.MigrationStatus.APPLIED,
                ),
                pgdm.MigrationStepRecord(
                    migration_record_id=prior_fail.migration_record_id,
                    step_index=99,
                    op_kind=create_tbl_step.op_kind,
                    target_table=create_tbl_step.target_table,
                    sql_text=create_tbl_step.sql,
                    lock_mode_type_id=int(create_tbl_step.lock_mode),
                    hazard_level_type_id=int(create_tbl_step.hazard_level),
                    transactional=create_tbl_step.transactional,
                    migration_status_type_id=pgdm.MigrationStatus.APPLIED,
                ),
            ],
        )
    )

    applied = await pgdm.upgrade_schema(pg_db, [mig_reorder], schema="core")
    assert len(applied) == 1
    events = await pgdm.migration_events(pg_db, migration_record_id=applied[0].migration_record_id)
    assert [e.migration_event_type_id for e in events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_SKIP,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]
    snap = await pgdm.introspect_schema(pg_db, "core")
    assert any(i.name == idx_name and i.valid for i in snap.tables["region"].indexes)

    # Part B: Two identical-signature RunPython steps (sql_text=None, target_table=None) track
    #         occurrence count so step 0 skips on retry while step 1 still executes.
    calls: list[str] = []
    fail_second = True

    async def _first(_tx: pgd.Transaction) -> None:
        calls.append("first")

    async def _second(_tx: pgd.Transaction) -> None:
        calls.append("second")
        if fail_second:
            raise RuntimeError("second python step failed")

    mig_dup_py = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="duplicate_run_python_occurrence",
        ops=(
            pgdm.RunPython(name="first", fn=_first),
            pgdm.RunPython(name="second", fn=_second),
        ),
    )
    with pytest.raises(RuntimeError, match="second python step failed"):
        await pgdm.upgrade_schema(pg_db, [mig_reorder, mig_dup_py], schema="core")
    assert calls == ["first", "second"]

    fail_second = False
    resumed_py = await pgdm.upgrade_schema(pg_db, [mig_reorder, mig_dup_py], schema="core")
    assert [r.version for r in resumed_py] == [mig_dup_py.version]
    assert calls == ["first", "second", "second"]
    py_events = await pgdm.migration_events(
        pg_db, migration_record_id=resumed_py[0].migration_record_id
    )
    assert [e.migration_event_type_id for e in py_events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_SKIP,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]

    # Part C: Distinct RunPython steps carry their PythonAction.name in StepKey / sql_text, so
    #         removing an already-completed step_a while fixing step_b runs step_b and reports
    #         step_a as orphaned instead of erroneously skipping step_b.
    edited_calls: list[str] = []
    fail_step_b = True

    async def _step_a(_tx: pgd.Transaction) -> None:
        edited_calls.append("step_a")

    async def _step_b(_tx: pgd.Transaction) -> None:
        edited_calls.append("step_b")
        if fail_step_b:
            raise RuntimeError("step_b failed")

    ver_edited = pgdm.new_migration_version()
    mig_ab = pgdm.Migration(
        version=ver_edited,
        title="distinct_run_python_edit",
        ops=(
            pgdm.RunPython(name="step_a", fn=_step_a),
            pgdm.RunPython(name="step_b", fn=_step_b),
        ),
    )
    with pytest.raises(RuntimeError, match="step_b failed"):
        await pgdm.upgrade_schema(pg_db, [mig_reorder, mig_dup_py, mig_ab], schema="core")
    assert edited_calls == ["step_a", "step_b"]

    # Operator edits the failed migration: drops step_a, fixes step_b, and retries.
    fail_step_b = False
    mig_b_only = pgdm.Migration(
        version=ver_edited,
        title="distinct_run_python_edit",
        ops=(pgdm.RunPython(name="step_b", fn=_step_b),),
    )
    resumed_b = await pgdm.upgrade_schema(
        pg_db, [mig_reorder, mig_dup_py, mig_b_only], schema="core"
    )
    assert [r.version for r in resumed_b] == [ver_edited]
    assert edited_calls == ["step_a", "step_b", "step_b"]
    b_events = await pgdm.migration_events(
        pg_db, migration_record_id=resumed_b[0].migration_record_id
    )
    assert [e.migration_event_type_id for e in b_events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]
    assert "run_python:step_a" in (b_events[-1].detail or "")

    # Part D: Legacy NULL sql_text rows on run_python steps still fall back to occurrence-count.
    legacy_calls: list[str] = []

    async def _legacy_one(_tx: pgd.Transaction) -> None:
        legacy_calls.append("one")

    async def _legacy_two(_tx: pgd.Transaction) -> None:
        legacy_calls.append("two")

    mig_legacy = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="legacy_null_run_python",
        ops=(
            pgdm.RunPython(name="legacy_one", fn=_legacy_one),
            pgdm.RunPython(name="legacy_two", fn=_legacy_two),
        ),
    )
    prior_legacy = await pg_db.one(
        pgd.insert(pgdm.MigrationRecord)
        .values(
            pgdm.MigrationRecord(
                target_schema="core",
                version=mig_legacy.version,
                title=mig_legacy.title,
                migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
                migration_status_type_id=pgdm.MigrationStatus.FAILED,
                checksum=mig_legacy.checksum,
                error_detail="simulated pre-named run_python failure",
            )
        )
        .returning(pgdm.MigrationRecord)
    )
    await pg_db.execute(
        pgd.insert(pgdm.MigrationStepRecord).values(
            pgdm.MigrationStepRecord(
                migration_record_id=prior_legacy.migration_record_id,
                step_index=0,
                op_kind="run_python",
                target_table=None,
                sql_text=None,
                lock_mode_type_id=int(pgdm.LockMode.NONE),
                hazard_level_type_id=int(pgdm.HazardLevel.SAFE),
                transactional=True,
                migration_status_type_id=pgdm.MigrationStatus.APPLIED,
            )
        )
    )
    resumed_legacy = await pgdm.upgrade_schema(
        pg_db, [mig_reorder, mig_dup_py, mig_b_only, mig_legacy], schema="core"
    )
    assert [r.version for r in resumed_legacy] == [mig_legacy.version]
    assert legacy_calls == ["two"]
