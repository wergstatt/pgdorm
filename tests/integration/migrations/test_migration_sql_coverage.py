"""Live integration tests closing reachable SQL AST coverage branches in `pgdorm.migrate`."""

import importlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm.testing import SqlCoverageRecorder, TestDB
from tests.test_support.dorm import (
    Dormitory,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
    StageGuestFeed,
)

_RUST_DDL = importlib.import_module("pgdorm._pgdorm").RustCompiledDdl

pytestmark = pytest.mark.integration


async def test_extension_installed_covers_true_and_false_branches(pg_db: TestDB) -> None:
    with SqlCoverageRecorder(sources=("pgdorm.migrate",)) as cov:
        assert await pgm_catalog.extension_installed(pg_db, "plpgsql") is True
        assert await pgm_catalog.extension_installed(pg_db, "plpgsql_check") is False

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    assert report.total_branches == 2
    assert report.covered_branches == 2
    report.assert_min_coverage(100.0)


@pytest.mark.pool_mode("direct")
async def test_canon_with_neighboring_pg_temp_table_and_index(pg_db: TestDB) -> None:
    # Create permanent tables with defaults so pg_attrdef has non-temp rows too.
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room)
    # A dedicated 1-connection direct pool guarantees the session-lived pg_temp table
    # persists into the canonicalization transaction and is dropped cleanly on pool.close().
    single_pool = await pg.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path=pg_db.schema,
        pool_mode=pg.enums.PoolMode.DIRECT,
    )
    try:
        neighbor_spec = replace(
            StageGuestFeed._to_ir_spec(),
            temp_mode=pg.enums.OnCommit.DELETE_ROWS,
        )
        idx_spec = pgm_catalog.CreateIndexDdlSpec(
            schema="pg_temp",
            table="stage_guest_feed",
            name="idx_stage_guest_feed_neighbor",
            columns=["email"],
        )
        async with single_pool.transaction() as tx:
            for ddl in _RUST_DDL.create_table_from_ir(neighbor_spec):
                await tx._rust.execute_ddl(ddl)
            await tx._rust.execute_ddl(_RUST_DDL.create_index(idx_spec))

        pgm_catalog.clear_canon_cache()
        desired = pgm_catalog.snapshot_from_tables(Room, schema=pg_db.schema)

        with SqlCoverageRecorder(sources=("pgdorm.migrate",)) as cov:
            canon = await pgm_catalog.canonicalize_snapshot_with_pg(single_pool, desired)

        assert canon.tables["room"].checks
        assert canon.tables["room"].indexes

        report = cov.report()
        assert report.probe_error_queries == ()
        assert report.unacknowledged_unprobeable_queries == ()
        assert report.total_branches >= 20
        report.assert_min_coverage(100.0)
    finally:
        await single_pool.close()


async def test_ledger_null_lease_and_missing_id_update_guards(pg_db: TestDB) -> None:
    await pgm_exec.ensure_pgdorm_schema(pg_db)
    await pgm.sync_schema(pg_db, (Region, SpeciesType), title="cov_seed")
    seed_latest = await pgm_exec.latest_applied(pg_db, target_schema=pg_db.schema)
    assert seed_latest is not None
    seed_parent = seed_latest[0].version

    snap = pgm_catalog.snapshot_from_tables(Region, SpeciesType, schema=pg_db.schema)
    empty_plan = pgm.MigrationPlan(
        version="20990101_000001",
        title="cov_empty",
        ops=(),
        steps=(),
        hazards=(),
        checksum=pg.new_uuidv7(),
        target_snapshot=snap,
    )
    now_utc = datetime.now(UTC)

    # Seed an unrelated-schema MigrationRecord so target_schema = $1 evaluates FALSE as well.
    await pg_db.execute(
        pg.insert(pgm_exec.MigrationRecord).values(
            pgm_exec.MigrationRecord(
                version="20990101_000000",
                title="other_schema_row",
                checksum=pg.new_uuidv7(),
                target_schema=f"{pg_db.schema}_other",
                migration_status_type_id=pgm_exec.MigrationStatus.APPLIED,
                migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                ops_json=[],
                schema_snapshot={},
                finished_at=now_utc,
                duration_ms=1,
            )
        )
    )

    with SqlCoverageRecorder(sources=("pgdorm.migrate",)) as cov:
        # Case A: NULL lease_expires_at -> lease_expires_at < $1 is UNKNOWN (never reclaimed).
        null_lease_row = await pg_db.one(
            pg.insert(pgm_exec.MigrationRecord)
            .values(
                pgm_exec.MigrationRecord(
                    version="20990101_000002",
                    title="null_lease",
                    checksum=pg.new_uuidv7(),
                    target_schema=pg_db.schema,
                    migration_status_type_id=pgm_exec.MigrationStatus.RUNNING,
                    migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                    ops_json=[],
                    schema_snapshot={},
                    lease_expires_at=None,
                )
            )
            .returning(pgm_exec.MigrationRecord)
        )
        with pytest.raises(pgm.MigrationLockError):
            await pgm_exec.acquire_running(
                pg_db,
                target_schema=pg_db.schema,
                plan=empty_plan,
                mode=pgm_catalog.MigrationModeEnum.SYNC,
                parent_version=None,
                start_detail="null_lease_check",
            )
        still_running = await pg_db.one(
            pg.select(pgm_exec.MigrationRecord).where(
                pgm_exec.MigrationRecord.migration_id == null_lease_row.migration_id
            )
        )
        assert still_running.migration_status_type_id == pgm_catalog.MigrationStatusEnum.RUNNING

        # Case B: live lease (FALSE) -> blocked; expired lease (TRUE) -> stolen.
        await pg_db.execute(
            pg.update(pgm_exec.MigrationRecord)
            .set(lease_expires_at=now_utc + timedelta(hours=1))
            .where(pgm_exec.MigrationRecord.migration_id == null_lease_row.migration_id)
        )
        with pytest.raises(pgm.MigrationLockError):
            await pgm_exec.acquire_running(
                pg_db,
                target_schema=pg_db.schema,
                plan=empty_plan,
                mode=pgm_catalog.MigrationModeEnum.SYNC,
                parent_version=None,
                start_detail="live_lease_check",
            )
        await pg_db.execute(
            pg.update(pgm_exec.MigrationRecord)
            .set(lease_expires_at=now_utc - timedelta(minutes=5))
            .where(pgm_exec.MigrationRecord.migration_id == null_lease_row.migration_id)
        )
        mid = await pgm_exec.acquire_running(
            pg_db,
            target_schema=pg_db.schema,
            plan=empty_plan,
            mode=pgm_catalog.MigrationModeEnum.SYNC,
            parent_version=seed_parent,
            start_detail="steal_expired_lease",
        )

        # Case C: complete_migration 0-row FK guard + 1-row success.
        with pytest.raises(pg.ForeignKeyViolationError):
            await pgm_exec.complete_migration(
                pg_db,
                migration_id=999_999_999,
                snapshot=snap,
                duration_ms=0,
                detail="missing",
            )
        await pgm_exec.complete_migration(
            pg_db,
            migration_id=mid,
            snapshot=snap,
            duration_ms=1,
            detail="ok",
        )

        # Case D: fail_migration 0-row idempotent no-op + 1-row success.
        await pgm_exec.fail_migration(
            pg_db,
            migration_id=999_999_999,
            duration_ms=0,
            error_detail="noop",
        )
        mid2 = await pgm_exec.acquire_running(
            pg_db,
            target_schema=pg_db.schema,
            plan=replace(empty_plan, version="20990101_000003"),
            mode=pgm_catalog.MigrationModeEnum.SYNC,
            parent_version=None,
            start_detail="for_fail_test",
        )
        await pgm_exec.fail_migration(
            pg_db,
            migration_id=mid2,
            duration_ms=1,
            error_detail="boom",
        )

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    report.assert_min_coverage(100.0)


async def test_audit_boundary_and_external_fk_dropped_column_coverage(pg_db: TestDB) -> None:
    other_schema = f"{pg_db.schema}_ext"
    await pg_db.create_schema(other_schema, if_not_exists=True)
    try:
        # Build Region + Dormitory in both schemas using Dormitory IR specs (0 local tables).
        managed_reg = replace(Region._to_ir_spec(), schema=pg_db.schema, foreign_keys=[])
        ext_reg = replace(Region._to_ir_spec(), schema=other_schema, foreign_keys=[])
        managed_dorm = replace(Dormitory._to_ir_spec(), schema=pg_db.schema, foreign_keys=[])
        ext_dorm = replace(Dormitory._to_ir_spec(), schema=other_schema, foreign_keys=[])

        async with pg_db.transaction() as tx:
            for spec in (managed_reg, ext_reg, managed_dorm, ext_dorm):
                for ddl in _RUST_DDL.create_table_from_ir(spec):
                    await tx._rust.execute_ddl(ddl)
            # Enable RLS + policy in BOTH schemas so polrelid = ANY($1) hits TRUE and FALSE.
            for sch in (pg_db.schema, other_schema):
                await tx._rust.execute_ddl(_RUST_DDL.enable_rls(sch, "region", False))
                await pgm.apply_ddl(
                    tx,
                    pgm.CreatePolicy(table="region", name="p_all", using_sql="true"),
                    schema=sch,
                )
            # Drop a column on external target so _resolve_external_fk_targets hits attisdropped.
            await tx._rust.execute_ddl(
                _RUST_DDL.drop_column(other_schema, "region", "parent_region_id")
            )

        # Add one outward FK (managed -> ext) and one inward FK (ext -> managed).
        fk_plan = pgm.compile_plan(
            (
                pgm.AddForeignKey(
                    table="dormitory",
                    schema=pg_db.schema,
                    fk=pgm.FkSnapshot(
                        name="fk_dorm_ext_region",
                        columns=("region_id",),
                        ref_schema=other_schema,
                        ref_table="region",
                        ref_columns=("region_id",),
                    ),
                ),
                pgm.AddForeignKey(
                    table="dormitory",
                    schema=other_schema,
                    fk=pgm.FkSnapshot(
                        name="fk_ext_dorm_managed_region",
                        columns=("region_id",),
                        ref_schema=pg_db.schema,
                        ref_table="region",
                        ref_columns=("region_id",),
                    ),
                ),
            ),
            schema=pg_db.schema,
            online=False,
        )
        async with pg_db.transaction() as tx:
            for step in fk_plan.steps:
                assert isinstance(step.action, pgm_catalog.DdlAction)
                await tx._rust.execute_ddl(step.action.ddl)

        with SqlCoverageRecorder(sources=("pgdorm.migrate",)) as cov:
            audit_report = await pgm.audit_schema(pg_db, schema=pg_db.schema)

        blocker_codes = {b.code for b in audit_report.blockers}
        assert {"CROSS_SCHEMA_FK_OUTWARD", "CROSS_SCHEMA_FK_INWARD"}.issubset(blocker_codes)
        report = cov.report()
        assert report.probe_error_queries == ()
        assert report.unacknowledged_unprobeable_queries == ()
    finally:
        await pg_db.drop_schema(other_schema, if_exists=True, cascade=True)
