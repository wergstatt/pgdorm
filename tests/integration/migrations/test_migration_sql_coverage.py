"""Live integration tests closing reachable SQL AST coverage branches in `pgdorm.migrate`."""

import importlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm import typing as pgt
from pgdorm.query._internal import CompiledDdl
from pgdorm.testing import PgContainerInfo, SqlCoverageConfig, SqlCoverageRecorder, TestDB
from tests.test_support.dorm import (
    Dormitory,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
    StageGuestFeed,
)
from tests.test_support.onboarding import load_sql_schema

pytestmark = pytest.mark.integration


@pytest.mark.pool_mode("direct")
async def test_canon_with_neighboring_pg_temp_table_and_index(pg_db: TestDB) -> None:
    # Create permanent tables with defaults and a policy so pg_attrdef/pg_policy have non-temp rows.
    assert pg_db.schema is not None
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room)
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreatePolicy(
            table=Region,
            policy=pgdm.PolicySnapshot(
                name="p_perm_region_cov",
                permissive=True,
                cmd=pgdm.enums.PolicyCmd.ALL,
                roles=("PUBLIC",),
                using_sql="region_id > 0",
            ),
        ),
        schema=pg_db.schema,
    )
    # A dedicated 1-connection direct pool guarantees the session-lived pg_temp table
    # persists into the canonicalization transaction and is dropped cleanly on pool.close().
    single_pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path=pg_db.schema,
        pool_mode=pgd.enums.PoolMode.DIRECT,
    )
    try:
        neighbor_spec = replace(
            StageGuestFeed._to_ir_spec(),
            temp_mode=pgd.enums.OnCommit.DELETE_ROWS,
        )
        idx_spec = pgm_catalog.CreateIndexDdlSpec(
            schema="pg_temp",
            table="stage_guest_feed",
            name="idx_stage_guest_feed_neighbor",
            columns=("email",),
        )
        async with single_pool.transaction() as tx:
            for ddl in CompiledDdl.create_table_from_ir(neighbor_spec):
                await pgdm.execute_step(
                    tx,
                    pgdm.MigrationStep(
                        op_kind="create_table",
                        description="setup temp table",
                        action=pgm_catalog.DdlAction(ddl=ddl),
                    ),
                )
            await pgdm.execute_step(
                tx,
                pgdm.MigrationStep(
                    op_kind="create_index",
                    description="setup temp index",
                    action=pgm_catalog.DdlAction(ddl=CompiledDdl.create_index(idx_spec)),
                ),
            )
            canon_rows_mod = importlib.import_module("pgdorm.migrate._catalog._canon")
            await pgdm.execute_step(
                tx,
                pgdm.MigrationStep(
                    op_kind="create_policy",
                    description="setup temp policy",
                    action=pgm_catalog.DdlAction(
                        ddl=canon_rows_mod.build_temp_policy_ddl(
                            "stage_guest_feed",
                            pgdm.PolicySnapshot(
                                name="p_neighbor_tmp",
                                permissive=True,
                                cmd=pgdm.enums.PolicyCmd.ALL,
                                roles=("PUBLIC",),
                                using_sql="true",
                            ),
                        )
                    ),
                ),
            )

        importlib.import_module("pgdorm.migrate._catalog._canon")._TABLE_CANON_CACHE.clear()
        desired = pgm_catalog.snapshot_from_tables(Room, schema=pg_db.schema)
        pol_room = replace(
            desired.tables["room"],
            policies=(
                pgdm.PolicySnapshot(
                    name="p_room_cov",
                    permissive=True,
                    cmd=pgdm.enums.PolicyCmd.ALL,
                    roles=("PUBLIC",),
                    using_sql="room_id > 0",
                ),
            ),
        )
        desired_pol = replace(desired, tables={"room": pol_room})

        with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
            canon = await pgm_catalog.canonicalize_snapshot_with_pg(single_pool, desired)
            canon_mod = importlib.import_module("pgdorm.migrate._catalog._canon")
            await canon_mod._run_fallback_canon(single_pool, desired_pol, has_trgm=False)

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
    assert pg_db.schema is not None
    await pgm_exec.ensure_pgdorm_schema(pg_db)
    await pgdm.sync_schema(pg_db, (Region, SpeciesType), title="cov_seed")
    seed_latest = await pgm_exec.latest_applied(pg_db, target_schema=pg_db.schema)
    assert seed_latest is not None
    seed_parent = seed_latest.version

    snap = pgm_catalog.snapshot_from_tables(Region, SpeciesType, schema=pg_db.schema)
    empty_plan = pgt.MigrationPlan(
        version="20990101_000001",
        title="cov_empty",
        ops=(),
        steps=(),
        hazards=(),
        checksum=pgd.new_uuidv7(),
        target_snapshot=snap,
    )
    now_utc = datetime.now(UTC)

    # Seed an unrelated-schema MigrationRecord so target_schema = $1 evaluates FALSE as well.
    await pg_db.execute(
        pgd.insert(pgm_exec.MigrationRecord).values(
            pgm_exec.MigrationRecord(
                version="20990101_000000",
                title="other_schema_row",
                checksum=pgd.new_uuidv7(),
                target_schema=f"{pg_db.schema}_other",
                migration_status_type_id=pgm_exec.MigrationStatus.APPLIED,
                migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                finished_at=now_utc,
                duration_ms=1,
            )
        )
    )

    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        # Case A: NULL lease_expires_at -> lease_expires_at < $1 is UNKNOWN (never reclaimed).
        null_lease_row = await pg_db.one(
            pgd.insert(pgm_exec.MigrationRecord)
            .values(
                pgm_exec.MigrationRecord(
                    version="20990101_000002",
                    title="null_lease",
                    checksum=pgd.new_uuidv7(),
                    target_schema=pg_db.schema,
                    migration_status_type_id=pgm_exec.MigrationStatus.RUNNING,
                    migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                    lease_expires_at=None,
                )
            )
            .returning(pgm_exec.MigrationRecord)
        )
        with pytest.raises(pgdm.MigrationLockError):
            await pgm_exec.acquire_running(
                pg_db,
                target_schema=pg_db.schema,
                plan=empty_plan,
                mode=pgm_catalog.MigrationModeEnum.SYNC,
                parent_version=None,
                start_detail="null_lease_check",
            )
        still_running = await pg_db.one(
            pgd.select(pgm_exec.MigrationRecord).where(
                pgm_exec.MigrationRecord.migration_record_id == null_lease_row.migration_record_id
            )
        )
        assert still_running.migration_status_type_id == pgm_catalog.MigrationStatusEnum.RUNNING

        # Case B: live lease (FALSE) -> blocked; expired lease (TRUE) -> stolen.
        await pg_db.execute(
            pgd.update(pgm_exec.MigrationRecord)
            .set(lease_expires_at=now_utc + timedelta(hours=1))
            .where(
                pgm_exec.MigrationRecord.migration_record_id == null_lease_row.migration_record_id
            )
        )
        with pytest.raises(pgdm.MigrationLockError):
            await pgm_exec.acquire_running(
                pg_db,
                target_schema=pg_db.schema,
                plan=empty_plan,
                mode=pgm_catalog.MigrationModeEnum.SYNC,
                parent_version=None,
                start_detail="live_lease_check",
            )
        await pg_db.execute(
            pgd.update(pgm_exec.MigrationRecord)
            .set(lease_expires_at=now_utc - timedelta(minutes=5))
            .where(
                pgm_exec.MigrationRecord.migration_record_id == null_lease_row.migration_record_id
            )
        )
        mid = await pgm_exec.acquire_running(
            pg_db,
            target_schema=pg_db.schema,
            plan=empty_plan,
            mode=pgm_catalog.MigrationModeEnum.SYNC,
            parent_version=seed_parent,
            start_detail="steal_expired_lease",
        )

        # Case C: complete_migration 0-row fence + 1-row success + no bogus COMPLETE event on retry.
        with pytest.raises(pgdm.MigrationLockError):
            await pgm_exec.complete_migration(
                pg_db,
                migration_record_id=999_999_999,
                snapshot=snap,
                duration_ms=0,
                detail="missing",
            )
        await pgm_exec.complete_migration(
            pg_db,
            migration_record_id=mid,
            snapshot=snap,
            duration_ms=1,
            detail="ok",
        )
        with pytest.raises(pgdm.MigrationLockError):
            await pgm_exec.complete_migration(
                pg_db,
                migration_record_id=mid,
                snapshot=snap,
                duration_ms=1,
                detail="already_applied",
            )
        mid_events = await pgdm.migration_events(pg_db, migration_record_id=mid)
        complete_events = [
            e for e in mid_events if e.migration_event_type_id is pgdm.MigrationEventType.COMPLETE
        ]
        assert len(complete_events) == 1

        # Case D: fail_migration 0-row idempotent no-op + 1-row success.
        await pgm_exec.fail_migration(
            pg_db,
            migration_record_id=999_999_999,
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
            migration_record_id=mid2,
            duration_ms=1,
            error_detail="boom",
        )
        assert await pgm_exec.latest_applied(pg_db, target_schema=pg_db.schema) is not None
        assert await pgdm.migration_history(pg_db, schema=pg_db.schema)

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    report.assert_min_coverage(100.0)


async def test_audit_boundary_and_external_fk_dropped_column_coverage(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    assert pg_db.schema is not None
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
                for ddl in CompiledDdl.create_table_from_ir(spec):
                    await pgdm.execute_step(
                        tx,
                        pgdm.MigrationStep(
                            op_kind="create_table",
                            description="setup table",
                            action=pgm_catalog.DdlAction(ddl=ddl),
                        ),
                    )
            # Enable RLS + policy in BOTH schemas so polrelid = ANY($1) hits TRUE and FALSE.
            for sch in (pg_db.schema, other_schema):
                await pgdm.apply_ddl(tx, pgdm.EnableRls(table="region"), schema=sch)
                await pgdm.apply_ddl(
                    tx,
                    pgdm.CreatePolicy(table="region", name="p_all", using=pgd.lit(True)),
                    schema=sch,
                )
            # Drop a column on external target so _resolve_external_fk_targets hits attisdropped.
            await pgdm.apply_ddl(
                tx,
                pgdm.DropColumn(table="region", column="parent_region_id"),
                schema=other_schema,
            )

        # Add unmanaged GIN index, expression+DESC index, opclass index, constraint trigger,
        # and an unmanaged-schema partitioned table so every catalog SQL & Python branch executes.
        load_sql_schema(
            pg_db,
            pg_info,
            f'CREATE TABLE "{other_schema}".ext_part (k int NOT NULL) PARTITION BY RANGE (k);\n'
            f'CREATE INDEX ix_reg_inc ON "{pg_db.schema}".region (name) INCLUDE (code);\n'
            f'CREATE INDEX ix_reg_expr_desc ON "{pg_db.schema}".region '
            "USING btree (lower(name) DESC NULLS LAST, (code || name));\n"
            f'CREATE INDEX ix_reg_pat ON "{pg_db.schema}".region (name text_pattern_ops);\n'
            f'CREATE OR REPLACE FUNCTION "{pg_db.schema}".noop_ctrg() RETURNS trigger '
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;\n"
            f'CREATE CONSTRAINT TRIGGER ctrg_reg AFTER INSERT ON "{pg_db.schema}".region '
            f'FOR EACH ROW EXECUTE FUNCTION "{pg_db.schema}".noop_ctrg();\n',
        )

        # Add one outward FK (managed -> ext) and one inward FK (ext -> managed).
        fk_plan = pgdm.compile_plan(
            (
                pgdm.AddForeignKey(
                    table="dormitory",
                    schema=pg_db.schema,
                    fk=pgdm.FkSnapshot(
                        name="fk_dorm_ext_region",
                        columns=("region_id",),
                        ref_schema=other_schema,
                        ref_table="region",
                        ref_columns=("region_id",),
                    ),
                ),
                pgdm.AddForeignKey(
                    table="dormitory",
                    schema=other_schema,
                    fk=pgdm.FkSnapshot(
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
                await pgdm.execute_step(tx, step)

        with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
            cross_fks = await pgm_catalog.find_live_cross_boundary_fks(pg_db, (pg_db.schema,))
            live_snap = await pgdm.introspect_schema(pg_db, pg_db.schema)

        directions = {fk.direction for fk in cross_fks}
        assert {"outward", "inward"}.issubset(directions)
        assert any(ix.include for ix in live_snap.tables["region"].indexes)
        report = cov.report()
        assert report.probe_error_queries == ()
        assert report.unacknowledged_unprobeable_queries == ()

        # Cover expression + opclass canonicalization, QueryAction execute_step, CLI doctor,
        # and pending-ops schema resolution.
        canon_in = pgdm.SchemaSnapshot(
            schema=pg_db.schema,
            tables={
                "region": pgdm.TableSnapshot(
                    name="region",
                    schema=pg_db.schema,
                    columns=(
                        pgdm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True),
                        pgdm.ColumnSnapshot(name="name", pg_type="text"),
                    ),
                    indexes=(
                        pgdm.IndexSnapshot(
                            name="ix_expr", columns=("expr_0",), exprs=("lower(name)",)
                        ),
                        pgdm.IndexSnapshot(
                            name="ix_pat", columns=("name",), opclasses=("text_pattern_ops",)
                        ),
                        pgdm.IndexSnapshot(
                            name="ix_trgm",
                            columns=("name",),
                            using="gin",
                            opclasses=("gin_trgm_ops",),
                        ),
                    ),
                )
            },
        )
        canon_out = await pgm_catalog.canonicalize_snapshot_with_pg(pg_db, canon_in)
        assert canon_out.tables["region"].indexes
        sync_plan = pgdm.compile_plan(
            (
                pgdm.CreateTable(
                    table=pgdm.TableSnapshot(
                        name="cov_type",
                        schema=pg_db.schema,
                        columns=(
                            pgdm.ColumnSnapshot(
                                name="cov_type_id", pg_type="integer", primary_key=True
                            ),
                            pgdm.ColumnSnapshot(name="code", pg_type="text"),
                        ),
                    )
                ),
                pgdm.SyncTypeTable(
                    table="cov_type",
                    schema=pg_db.schema,
                    pk_column="cov_type_id",
                    pk_pg_type="integer",
                    seeds=(("1", "ok"),),
                ),
            ),
            schema=pg_db.schema,
        )
        for step in sync_plan.steps:
            await pgdm.execute_step(pg_db, step)
        m_create_sch = pgdm.Migration(
            version="20990101_000099",
            title="create_aux_schema",
            ops=(pgdm.CreateSchema(schema=f"{pg_db.schema}_aux"),),
        )
        await pgdm.upgrade_schema(pg_db, [m_create_sch], schema=pg_db.schema)
        await pg_db.drop_schema(f"{pg_db.schema}_aux", if_exists=True, cascade=True)
        assert await pgdm.run_cli(["doctor", "--dsn", pg_db.dsn]) == 0
        assert await pgdm.run_cli(["doctor", "--dsn", pg_db.dsn, "--json"]) == 0
    finally:
        await pg_db.drop_schema(other_schema, if_exists=True, cascade=True)


async def test_migrate_sql_branch_coverage_completeness(pg_db: TestDB) -> None:
    """Close remaining reachable SQL AST branches in catalog, ledger, backfill, and partitions."""
    assert pg_db.schema is not None
    await pgdm.ensure_pgdorm_schema(pg_db)
    sfx = pg_db.schema[-8:]
    r_parent, r_member = f"cov_p_{sfx}", f"cov_m_{sfx}"
    other_sch = f"{pg_db.schema}_other"
    hb1_sch, hb2_sch = f"{pg_db.schema}_hb1", f"{pg_db.schema}_hb2"
    backfill_mod = importlib.import_module("pgdorm.migrate._exec._backfill")
    lq_mod = importlib.import_module("pgdorm.migrate._exec._ledger_queries")
    tx_batch_mod = importlib.import_module("pgdorm.migrate._exec._tx_batch")
    part_mod = importlib.import_module("pgdorm.migrate._exec._partition_index")
    rec_cls = pgm_exec.MigrationRecord
    st_enum = pgm_catalog.MigrationStatusEnum
    mode_enum = pgm_catalog.MigrationModeEnum

    try:
        # 1. Dropped column + tracked role membership + non-table default privileges (4 branches).
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateRole(name=r_parent),
            pgdm.CreateRole(name=r_member),
            pgdm.GrantRole(role=r_parent, grantee=r_member),
            pgdm.AlterDefaultPrivileges(
                schema=pg_db.schema,
                role=r_member,
                object_kind=pgdm.enums.DefaultPrivilegeObject.SEQUENCES,
                privileges=(pgdm.enums.Privilege.USAGE,),
            ),
            schema=pg_db.schema,
        )
        await pg_db.create_all(Region)

        # 2. Ordinary dropped column (attisdropped=True) + partitioned table with 1 pre-attached
        # child and 1 unattached child (hits _fetch_attached_child_tables inhparent=ANY TRUE).
        drop_tbl = pgdm.TableSnapshot(
            name="cov_drop_tbl",
            schema=pg_db.schema,
            columns=(
                pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                pgdm.ColumnSnapshot(name="gone", pg_type="text", nullable=True),
            ),
            primary_key_columns=("id",),
        )
        part_tbl = pgdm.TableSnapshot(
            name="cov_part_log",
            schema=pg_db.schema,
            columns=(
                pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
                pgdm.ColumnSnapshot(name="bucket", pg_type="integer", primary_key=True),
            ),
            primary_key_columns=("id", "bucket"),
            partition_by=pgdm.PartitionSnapshot(
                strategy=pgdm.enums.PartitionStrategy.RANGE, columns=("bucket",)
            ),
        )
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateTable(table=drop_tbl),
            pgdm.DropColumn(table=f"{pg_db.schema}.cov_drop_tbl", column="gone"),
            pgdm.CreateTable(table=part_tbl),
            pgdm.CreatePartitions(
                table="cov_part_log",
                schema=pg_db.schema,
                partitions=(
                    pgdm.PartitionSpec(name="cov_part_log_p1", for_values="FROM (0) TO (100)"),
                    pgdm.PartitionSpec(name="cov_part_log_p2", for_values="FROM (100) TO (200)"),
                ),
            ),
            schema=pg_db.schema,
        )
        snap = await pgdm.introspect_schema(
            pg_db, pg_db.schema, tracked_roles=frozenset({r_parent, r_member})
        )
        assert any(r.name == r_parent for r in snap.roles)
        await pgdm.introspect_schema(pg_db, pg_db.schema, tracked_roles=frozenset({r_parent}))
        part_idx = pgdm.IndexSnapshot(name="ix_cov_part_id", columns=("id",))
        for pre_ddl in (
            part_mod._build_index_ddl(
                part_idx,
                schema=pg_db.schema,
                table="cov_part_log",
                index_name="ix_cov_part_id",
                concurrently=False,
                only=True,
            ),
            part_mod._build_index_ddl(
                part_idx,
                schema=pg_db.schema,
                table="cov_part_log_p1",
                index_name="ix_cov_part_id__cov_part_log_p1",
                concurrently=False,
                only=False,
            ),
            CompiledDdl.attach_index_partition(
                pg_db.schema, "ix_cov_part_id", pg_db.schema, "ix_cov_part_id__cov_part_log_p1"
            ),
        ):
            await pgdm.execute_step(
                pg_db,
                pgdm.MigrationStep(
                    op_kind="create_index",
                    description="pre-attach p1",
                    action=pgm_catalog.DdlAction(ddl=pre_ddl),
                ),
            )
        part_step = pgdm.MigrationStep(
            op_kind="create_index",
            description="online partitioned index",
            action=pgm_catalog.DdlAction(
                ddl=CompiledDdl.create_index(
                    pgm_catalog.CreateIndexDdlSpec(
                        schema=pg_db.schema,
                        table="cov_part_log",
                        name="ix_cov_part_id",
                        columns=("id",),
                        only=True,
                    )
                ),
                partitioned_index=pgm_catalog.PartitionedIndexTarget(
                    schema=pg_db.schema, table="cov_part_log", index=part_idx
                ),
            ),
            transactional=False,
        )
        await part_mod.execute_online_partitioned_index(pg_db, part_step)

        # 3. Backfill fenced lease check rejects a missing/lost lease, and unleased backfill
        # covers matching + non-matching Region rows across batches for full SQL coverage.
        await pg_db.execute(
            pgd.insert_many(
                Region,
                [
                    Region(code="Z9", name="Zeta"),
                    Region(code="Z8", name="Zeta"),
                    Region(code="Z0", name="Keep"),
                ],
            )
        )
        ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
        missing_lease = ledger_mod.MigrationLease(
            rec_id=999_999_999, target_schema=pg_db.schema, owner="ghost"
        )
        tok = backfill_mod.ACTIVE_MIGRATION_LEASE.set(missing_lease)
        try:
            with pytest.raises(pgdm.MigrationLockError, match="lost during backfill"):
                await pgdm.backfill_batches(
                    pg_db,
                    Region,
                    where=Region.name == "Zeta",
                    values={"name": "ZetaDone"},
                    batch_size=1,
                )
        finally:
            backfill_mod.ACTIVE_MIGRATION_LEASE.reset(tok)
        await pgdm.backfill_batches(
            pg_db,
            Region,
            where=Region.name == "Zeta",
            values={"name": "ZetaDone"},
            batch_size=1,
        )

        # 4. _acquire_with_parent_check + find_already_applied_steps FALSE branches (6 branches).
        ck1, ck2 = uuid4(), uuid4()
        await pg_db.execute(
            pgd.insert_many(
                rec_cls,
                [
                    rec_cls(
                        target_schema=other_sch,
                        version="20990101_000001",
                        title="other",
                        migration_mode_type_id=int(mode_enum.VERSIONED),
                        migration_status_type_id=int(st_enum.APPLIED),
                        checksum=ck1,
                    ),
                    rec_cls(
                        target_schema=pg_db.schema,
                        version="20990101_000005",
                        title="old_fail",
                        migration_mode_type_id=int(mode_enum.VERSIONED),
                        migration_status_type_id=int(st_enum.FAILED),
                        checksum=ck1,
                    ),
                    rec_cls(
                        target_schema=pg_db.schema,
                        version="20990101_000005",
                        title="applied",
                        migration_mode_type_id=int(mode_enum.VERSIONED),
                        migration_status_type_id=int(st_enum.APPLIED),
                        checksum=ck1,
                    ),
                    rec_cls(
                        target_schema=pg_db.schema,
                        version="20990101_000005",
                        title="diff_ck",
                        migration_mode_type_id=int(mode_enum.VERSIONED),
                        migration_status_type_id=int(st_enum.FAILED),
                        checksum=ck2,
                    ),
                ],
            )
        )
        assert (
            await lq_mod.find_already_applied_steps(
                pg_db, target_schema=pg_db.schema, version="20990101_000005", checksum=ck1
            )
            == {}
        )
        mid = await pgm_exec.acquire_running(
            pg_db,
            pgdm.compile_plan((), schema=pg_db.schema, version="20990101_000006", title="vp"),
            mode=mode_enum.VERSIONED,
            target_schema=pg_db.schema,
            parent_version="20990101_000005",
            verify_parent=True,
        )
        await pgm_exec.complete_migration(pg_db, mid, after_snapshot_hash="0" * 64, duration_ms=0)

        # 5. LeaseHeartbeat._loop locked_by FALSE (other owner) and UNKNOWN (NULL) (2 branches).
        hb_rows = await pg_db.all(
            pgd.insert_many(
                rec_cls,
                [
                    rec_cls(
                        target_schema=hb1_sch,
                        version="20990101_000007",
                        title="hb1",
                        migration_mode_type_id=int(mode_enum.SYNC),
                        migration_status_type_id=int(st_enum.RUNNING),
                        checksum=ck1,
                        locked_by="other-owner",
                        lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
                    ),
                    rec_cls(
                        target_schema=hb2_sch,
                        version="20990101_000008",
                        title="hb2",
                        migration_mode_type_id=int(mode_enum.SYNC),
                        migration_status_type_id=int(st_enum.RUNNING),
                        checksum=ck2,
                        locked_by=None,
                        lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
                    ),
                ],
            ).returning(rec_cls.migration_record_id)
        )
        for (hb_id,) in hb_rows:
            hb_lease = ledger_mod.MigrationLease(
                rec_id=int(hb_id), target_schema=hb1_sch, owner="my-owner", lease_seconds=1
            )
            hb = tx_batch_mod.LeaseHeartbeat(pg_db, hb_lease)
            hb._interval = 0.001
            await hb._loop()
            assert hb._lost is True
            assert await hb_lease.attach_backend(pg_db, 1, None) is False
    finally:
        await pg_db.execute(
            pgd.delete(rec_cls).where(rec_cls.target_schema.in_any((other_sch, hb1_sch, hb2_sch)))
        )
        await pgdm.apply_ddl(
            pg_db,
            pgdm.AlterDefaultPrivileges(
                schema=pg_db.schema,
                role=r_member,
                object_kind=pgdm.enums.DefaultPrivilegeObject.SEQUENCES,
                privileges=(pgdm.enums.Privilege.USAGE,),
                revoke=True,
            ),
            pgdm.RevokeRole(role=r_parent, grantee=r_member),
            schema=pg_db.schema,
        )
        for rname in (r_member, r_parent):
            await pgdm.execute_step(
                pg_db,
                pgdm.MigrationStep(
                    op_kind="drop_role",
                    description=f"drop {rname}",
                    action=pgm_catalog.DdlAction(ddl=CompiledDdl.drop_role(rname, if_exists=True)),
                ),
            )
