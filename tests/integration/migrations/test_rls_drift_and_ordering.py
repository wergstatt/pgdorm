"""Live PG 19 tests for RLS dependency ordering, PolicyCmd DDL, check_drift parity & typed ops."""

from datetime import date
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategory, RoomCategoryType

pytestmark = pytest.mark.integration


async def test_rls_dependency_ordering_and_policy_cmds_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    snap = pgdm.snapshot_from_tables(Region, Dormitory, schema="core")

    # Provide ops in reverse dependency order and let order_ops_by_dependencies() sort them
    raw_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreatePolicy(
            table=Dormitory,
            name="dorm_select_iso",
            using=Dormitory.dormitory_id > 0,
            cmd=pgdm.enums.PolicyCmd.SELECT,
        ),
        pgdm.CreatePolicy(
            table=Dormitory,
            name="dorm_insert_iso",
            with_check=Dormitory.dormitory_id > 0,
            cmd=pgdm.enums.PolicyCmd.INSERT,
        ),
        pgdm.CreatePolicy(
            table=Dormitory,
            name="dorm_update_iso",
            using=Dormitory.dormitory_id > 0,
            with_check=Dormitory.dormitory_id > 0,
            cmd=pgdm.enums.PolicyCmd.UPDATE,
        ),
        pgdm.CreatePolicy(
            table=Dormitory,
            name="dorm_delete_iso",
            using=Dormitory.dormitory_id > 0,
            cmd=pgdm.enums.PolicyCmd.DELETE,
        ),
        pgdm.ForceRls(table=Dormitory, force=True),
        pgdm.EnableRls(table=Dormitory, force=False),
        pgdm.CreateTable(table=snap.tables["dormitory"]),
        pgdm.CreateTable(table=snap.tables["region"]),
        pgdm.CreateSchema(schema="core", if_not_exists=True),
    )
    ordered = tuple(pgdm.order_ops_by_dependencies(raw_ops, schema="core"))
    assert [op.op_kind for op in ordered] == [
        "create_schema",
        "create_table",
        "create_table",
        "enable_rls",
        "force_rls",
        "create_policy",
        "create_policy",
        "create_policy",
        "create_policy",
    ]

    m_init = pgdm.Migration(version="20260701_aaaaaa", title="init_rls_ordered", ops=ordered)
    await pgdm.upgrade_schema(pg_db, (m_init,), schema="core", tables=(Region, Dormitory))

    live = await pgdm.introspect_schema(pg_db, "core")
    dorm_tbl = live.tables["dormitory"]
    assert dorm_tbl.rls_enabled is True
    assert dorm_tbl.rls_forced is True
    pols = {p.name: p for p in dorm_tbl.policies}
    assert {k: v.cmd for k, v in pols.items()} == {
        "dorm_select_iso": pgdm.enums.PolicyCmd.SELECT,
        "dorm_insert_iso": pgdm.enums.PolicyCmd.INSERT,
        "dorm_update_iso": pgdm.enums.PolicyCmd.UPDATE,
        "dorm_delete_iso": pgdm.enums.PolicyCmd.DELETE,
    }

    # Without tables=, drift checks out-of-band DB changes vs last migration (clean).
    # With tables=, drift also compares live RLS/policies against models (matching plan_migration).
    clean_oob = await pgdm.check_drift(pg_db, schema="core")
    assert clean_oob.in_sync, f"Unexpected out-of-band drift: {clean_oob.items}"
    model_drift = await pgdm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))
    assert not model_drift.in_sync
    assert any(it.kind == "disable_rls" for it in model_drift.pending)

    # Reverse-ordered teardown (DisableRls listed before DropPolicy) sorts cleanly and applies
    teardown_ops = tuple(
        pgdm.order_ops_by_dependencies(
            (
                pgdm.DisableRls(table=Dormitory),
                *(pgdm.DropPolicy(table=Dormitory, name=name) for name in sorted(pols)),
            ),
            schema="core",
        )
    )
    assert teardown_ops[-1].op_kind == "disable_rls"
    m_teardown = pgdm.Migration(version="20260701_aaaaab", title="teardown_rls", ops=teardown_ops)
    await pgdm.upgrade_schema(
        pg_db,
        (m_init, m_teardown),
        schema="core",
        tables=(Region, Dormitory),
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    after = await pgdm.introspect_schema(pg_db, "core")
    assert after.tables["dormitory"].rls_enabled is False
    assert after.tables["dormitory"].rls_forced is False
    assert after.tables["dormitory"].policies == ()
    assert (await pgdm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))).in_sync


async def test_check_drift_and_plan_migration_rls_parity_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    reg = pgd.Registry(Region, Dormitory)
    await pgdm.sync_schema(pg_db, reg, schema="core", title="init_core")

    m_rls = pgdm.Migration(
        version="20260702_aaaaaa",
        title="enable_dormitory_rls",
        ops=(
            pgdm.EnableRls(table=Dormitory, force=True),
            pgdm.CreatePolicy(
                table=Dormitory,
                name="dorm_tenant_iso",
                using=Dormitory.dormitory_id > 0,
                with_check=Dormitory.dormitory_id > 0,
                cmd=pgdm.enums.PolicyCmd.ALL,
            ),
        ),
    )
    await pgdm.upgrade_schema(pg_db, (m_rls,), schema="core", tables=reg)

    # 1. Without tables=, out-of-band drift vs last migration is clean; with tables=reg,
    #    drift flags the exact same pending RLS teardown ops as plan_migration.
    assert (await pgdm.check_drift(pg_db, schema="core")).in_sync

    teardown_plan = await pgdm.plan_migration(pg_db, reg, schema="core", title="diff_rls")
    assert [op.op_kind for op in teardown_plan.ops] == ["drop_policy", "disable_rls"]
    assert teardown_plan.has_breaking

    model_drift = await pgdm.check_drift(pg_db, schema="core", tables=reg)
    assert not model_drift.in_sync
    assert [it.kind for it in model_drift.pending] == ["drop_policy", "disable_rls"]

    # 2. Out-of-band drift on Region is caught by both schema-only and model-aware drift.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table=Region,
            column=pgdm.ColumnSnapshot(name="out_of_band_note", pg_type="text", nullable=True),
        ),
        schema="core",
    )
    assert not (await pgdm.check_drift(pg_db, schema="core")).in_sync
    report = await pgdm.check_drift(pg_db, schema="core", tables=reg)
    assert not report.in_sync
    assert any(it.table == "region" for it in report.items)
    assert any(it.kind == "schema_hash_mismatch" for it in report.items)

    # Restore Region back to match the last migration, then tamper with RLS out-of-band
    await pgdm.apply_ddl(
        pg_db,
        pgdm.DropColumn(table=Region, column="out_of_band_note"),
        schema="core",
    )
    assert (await pgdm.check_drift(pg_db, schema="core")).in_sync

    await pgdm.apply_ddl(
        pg_db,
        pgdm.DropPolicy(table=Dormitory, name="dorm_tenant_iso"),
        pgdm.DisableRls(table=Dormitory),
        schema="core",
    )
    rls_drift = await pgdm.check_drift(pg_db, schema="core", tables=reg)
    assert not rls_drift.in_sync
    assert any(it.kind == "schema_hash_mismatch" for it in rls_drift.items)


async def test_typed_table_and_column_ops_execute_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pgdm.sync_schema(pg_db, (Region, Dormitory), schema="core", title="init_core")

    typed_mig = pgdm.Migration(
        version="20260703_aaaaaa",
        title="typed_column_ops",
        ops=(
            pgdm.SetColumnDefault(table=Dormitory, column=Dormitory.name, default_sql="'Unnamed'"),
            pgdm.DropColumnDefault(table=Dormitory, column=Dormitory.name),
            pgdm.DropNotNull(table=Dormitory, column=Dormitory.name),
            pgdm.SetNotNull(table=Dormitory, column=Dormitory.name),
            pgdm.AnalyzeTable(table=Dormitory),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pg_db, (typed_mig,), schema="core", tables=(Region, Dormitory)
    )
    assert [r.version for r in applied] == ["20260703_aaaaaa"]
    assert (await pgdm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))).in_sync


async def test_create_policy_with_correlated_exists_subquery_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("ops", cascade=True)
    await pg_db.drop_schema("core", cascade=True)
    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    await pg_db.create_all(reg)

    m_policy = pgdm.Migration(
        version="20260704_aaaaaa",
        title="dormitory_subquery_rls",
        ops=(
            pgdm.EnableRls(table=Dormitory, force=True),
            pgdm.CreatePolicy(
                table=Dormitory,
                name="dorm_with_matching_room",
                using=pgd.exists(
                    pgd.select(Room).where(
                        Room.dormitory_id == Dormitory.dormitory_id,
                        Room.max_guests >= 2,
                    )
                ),
                cmd=pgdm.enums.PolicyCmd.SELECT,
            ),
        ),
    )
    await pgdm.upgrade_schema(pg_db, (m_policy,), schemas=("core", "ops"), tables=reg)

    live = await pgdm.introspect_schema(pg_db, "core")
    pols = {p.name: p for p in live.tables["dormitory"].policies}
    assert "dorm_with_matching_room" in pols
    assert pols["dorm_with_matching_room"].cmd == pgdm.enums.PolicyCmd.SELECT
    assert "EXISTS" in (pols["dorm_with_matching_room"].using_sql or "")

    # Verify policy enforces correlated EXISTS filtering live on PostgreSQL 19
    async with pg_db.transaction() as tx:
        region = await tx.one(
            pgd.insert(Region).values(Region(code="R1", name="North")).returning(Region)
        )
        d_with_room = await tx.one(
            pgd.insert(Dormitory)
            .values(
                Dormitory(
                    region_id=region.region_id,
                    code="BIG1",
                    name="Big Hall",
                    city="Berlin",
                    country="DE",
                    timezone="Europe/Berlin",
                    opened_on=date(2025, 1, 1),
                )
            )
            .returning(Dormitory)
        )
        await tx.one(
            pgd.insert(Dormitory)
            .values(
                Dormitory(
                    region_id=region.region_id,
                    code="EMP1",
                    name="Empty Hall",
                    city="Berlin",
                    country="DE",
                    timezone="Europe/Berlin",
                    opened_on=date(2025, 1, 1),
                )
            )
            .returning(Dormitory)
        )
        await tx.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=d_with_room.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=4,
                )
            )
        )

    # Create a non-superuser role via RBAC DDL to prove RLS policy filters rows cleanly
    role_name = f"dorm_rls_tester_{uuid4().hex[:8]}"
    await pgdm.apply_ddl(pg_db, pgdm.CreateRole(name=role_name))
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantSchema(schema="core", role=role_name, privileges=(pgd.enums.Privilege.USAGE,)),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantSchema(schema="ops", role=role_name, privileges=(pgd.enums.Privilege.USAGE,)),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantTable(
            schema="core",
            table="dormitory",
            role=role_name,
            privileges=(pgd.enums.Privilege.SELECT,),
        ),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.GrantTable(
            schema="ops", table="room", role=role_name, privileges=(pgd.enums.Privilege.SELECT,)
        ),
    )

    async with pg_db.transaction(role=pgd.Role(role_name)) as tx:
        visible = await tx.all(pgd.select(Dormitory))
        assert [d.name for d in visible] == ["Big Hall"]
