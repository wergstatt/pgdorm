"""Live integration tests for catalog, ledger, backfill, and partition SQL branch coverage."""

import importlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
from pgdorm.query._internal import CompiledDdl
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = pytest.mark.integration


async def test_migrate_sql_branch_coverage_completeness(pg_db: TestDB) -> None:
    """Close remaining reachable SQL AST branches in catalog, ledger, backfill, and partitions."""
    assert pg_db.schema is not None
    await pgdm.ensure_pgdorm_schema(pg_db)
    sfx = pg_db.schema[-8:]
    r_parent, r_member = f"cov_p_{sfx}", f"cov_m_{sfx}"
    other_sch = f"{pg_db.schema}_other"
    null_lock_sch = f"{pg_db.schema}_null_lock"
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
            pgd.insert(Region).values(
                [
                    Region(code="Z9", name="Zeta"),
                    Region(code="Z8", name="Zeta"),
                    Region(code="Z0", name="Keep"),
                ],
            )
        )
        ledger_mod = importlib.import_module("pgdorm.migrate._exec._ledger")
        # Seed RUNNING records (different locked_by + NULL locked_by) and an APPLIED record
        # so leased backfill probes hit migration_status_type_id FALSE and locked_by FALSE/UNKNOWN.
        running_other = await pg_db.one(
            pgd.insert(rec_cls)
            .values(
                rec_cls(
                    version="20990101_000097",
                    title="other_locker",
                    checksum=uuid4(),
                    target_schema=other_sch,
                    migration_status_type_id=pgm_exec.MigrationStatus.RUNNING,
                    migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                    locked_by="other-runner",
                )
            )
            .returning(rec_cls)
        )
        running_null_locker = await pg_db.one(
            pgd.insert(rec_cls)
            .values(
                rec_cls(
                    version="20990101_000098",
                    title="null_locker",
                    checksum=uuid4(),
                    target_schema=null_lock_sch,
                    migration_status_type_id=pgm_exec.MigrationStatus.RUNNING,
                    migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                    locked_by=None,
                )
            )
            .returning(rec_cls)
        )
        applied_other = await pg_db.one(
            pgd.insert(rec_cls)
            .values(
                rec_cls(
                    version="20990101_000099",
                    title="applied_other",
                    checksum=uuid4(),
                    target_schema=other_sch,
                    migration_status_type_id=pgm_exec.MigrationStatus.APPLIED,
                    migration_mode_type_id=pgm_exec.MigrationMode.SYNC,
                    locked_by="other-runner",
                )
            )
            .returning(rec_cls)
        )
        # Cover maybe_cancel_reclaimed FALSE branches on backend_start and application_name.
        other_be = await pg_db.one_or_none(
            pgd.select(pgm_catalog.PgStatActivity)
            .columns(pgm_catalog.PgStatActivity.pid, pgm_catalog.PgStatActivity.backend_start)
            .where(
                pgm_catalog.PgStatActivity.pid != pgd.func("pg_backend_pid", returns=int),
                pgm_catalog.PgStatActivity.backend_start.is_not_null(),
            )
            .order_by(pgm_catalog.PgStatActivity.pid)
            .limit(1)
        )
        assert other_be is not None
        assert other_be[1] is not None
        await ledger_mod.maybe_cancel_reclaimed(
            pg_db,
            [
                (999_999_999, other_be[0], datetime(2000, 1, 1, tzinfo=UTC)),
                (999_999_999, other_be[0], other_be[1]),
            ],
        )
        missing_lease = ledger_mod.MigrationLease(
            rec_id=999_999_999, target_schema=pg_db.schema, owner="ghost"
        )
        wrong_owner_lease = ledger_mod.MigrationLease(
            rec_id=running_other.migration_record_id, target_schema=pg_db.schema, owner="ghost"
        )
        null_owner_lease = ledger_mod.MigrationLease(
            rec_id=running_null_locker.migration_record_id,
            target_schema=pg_db.schema,
            owner="ghost",
        )
        applied_lease = ledger_mod.MigrationLease(
            rec_id=applied_other.migration_record_id, target_schema=pg_db.schema, owner="ghost"
        )
        spec_cur = backfill_mod._BatchSpec(
            table=Region,
            pk_col=Region.region_id,
            where=Region.name == "Zeta",
            resolved_values={"name": "ZetaDone"},
            batch_size=1,
            lock_timeout="2s",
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
            for lease_case in (wrong_owner_lease, null_owner_lease, applied_lease):
                backfill_mod.ACTIVE_MIGRATION_LEASE.set(lease_case)
                for cur_arg in (None, 0):
                    with pytest.raises(pgdm.MigrationLockError, match="lost during backfill"):
                        await backfill_mod._run_single_batch(pg_db, spec_cur, cursor=cur_arg)
        finally:
            backfill_mod.ACTIVE_MIGRATION_LEASE.reset(tok)
        await pg_db.execute(
            pgd.update(rec_cls)
            .set(migration_status_type_id=pgm_exec.MigrationStatus.APPLIED)
            .where(
                rec_cls.migration_record_id.in_any(
                    (running_other.migration_record_id, running_null_locker.migration_record_id)
                )
            )
        )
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
            pgd.insert(rec_cls).values(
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
            pgd.insert(rec_cls)
            .values(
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
            )
            .returning(rec_cls.migration_record_id)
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
            pgd.delete(rec_cls).where(
                rec_cls.target_schema.in_any((other_sch, null_lock_sch, hb1_sch, hb2_sch))
            )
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
