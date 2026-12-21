"""Live PG 19 tests for RLS dependency ordering, PolicyCmd DDL, check_drift parity & typed ops."""

from datetime import date
from uuid import uuid4

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategory, RoomCategoryType

pytestmark = pytest.mark.integration


async def test_rls_dependency_ordering_and_policy_cmds_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    snap = pgm.snapshot_from_tables(Region, Dormitory, schema="core")

    # Provide ops in reverse dependency order and let order_ops_by_dependencies() sort them
    raw_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.CreatePolicy(
            table=Dormitory,
            name="dorm_select_iso",
            using=Dormitory.dormitory_id > 0,
            cmd=pgm.enums.PolicyCmd.SELECT,
        ),
        pgm.CreatePolicy(
            table=Dormitory,
            name="dorm_insert_iso",
            with_check=Dormitory.dormitory_id > 0,
            cmd=pgm.enums.PolicyCmd.INSERT,
        ),
        pgm.CreatePolicy(
            table=Dormitory,
            name="dorm_update_iso",
            using=Dormitory.dormitory_id > 0,
            with_check=Dormitory.dormitory_id > 0,
            cmd=pgm.enums.PolicyCmd.UPDATE,
        ),
        pgm.CreatePolicy(
            table=Dormitory,
            name="dorm_delete_iso",
            using=Dormitory.dormitory_id > 0,
            cmd=pgm.enums.PolicyCmd.DELETE,
        ),
        pgm.ForceRls(table=Dormitory, force=True),
        pgm.EnableRls(table=Dormitory, force=False),
        pgm.CreateTable(table=snap.tables["dormitory"]),
        pgm.CreateTable(table=snap.tables["region"]),
        pgm.CreateSchema(schema="core", if_not_exists=True),
    )
    ordered = tuple(pgm.order_ops_by_dependencies(raw_ops, schema="core"))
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

    m_init = pgm.Migration(version="20260701_aaaaaa", title="init_rls_ordered", ops=ordered)
    await pgm.upgrade_schema(pg_db, (m_init,), schema="core", tables=(Region, Dormitory))

    live = await pgm.introspect_schema(pg_db, "core")
    dorm_tbl = live.tables["dormitory"]
    assert dorm_tbl.rls_enabled is True
    assert dorm_tbl.rls_forced is True
    pols = {p.name: p for p in dorm_tbl.policies}
    assert {k: v.cmd for k, v in pols.items()} == {
        "dorm_select_iso": pgm.enums.PolicyCmd.SELECT,
        "dorm_insert_iso": pgm.enums.PolicyCmd.INSERT,
        "dorm_update_iso": pgm.enums.PolicyCmd.UPDATE,
        "dorm_delete_iso": pgm.enums.PolicyCmd.DELETE,
    }

    # Intentional RLS + policies on managed tables do not trigger false-positive drift
    clean = await pgm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))
    assert clean.in_sync, f"Unexpected drift: {clean.items}"

    # Reverse-ordered teardown (DisableRls listed before DropPolicy) sorts cleanly and applies
    teardown_ops = tuple(
        pgm.order_ops_by_dependencies(
            (
                pgm.DisableRls(table=Dormitory),
                *(pgm.DropPolicy(table=Dormitory, name=name) for name in sorted(pols)),
            ),
            schema="core",
        )
    )
    assert teardown_ops[-1].op_kind == "disable_rls"
    m_teardown = pgm.Migration(version="20260701_aaaaab", title="teardown_rls", ops=teardown_ops)
    await pgm.upgrade_schema(
        pg_db,
        (m_init, m_teardown),
        schema="core",
        tables=(Region, Dormitory),
        policy=pgm.MigrationPolicy(allow_breaking=True),
    )
    after = await pgm.introspect_schema(pg_db, "core")
    assert after.tables["dormitory"].rls_enabled is False
    assert after.tables["dormitory"].rls_forced is False
    assert after.tables["dormitory"].policies == ()
    assert (await pgm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))).in_sync


async def test_check_drift_and_plan_migration_rls_parity_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    reg = pg.Registry(Region, Dormitory)
    await pgm.sync_schema(pg_db, reg, schema="core", title="init_core")

    m_rls = pgm.Migration(
        version="20260702_aaaaaa",
        title="enable_dormitory_rls",
        ops=(
            pgm.EnableRls(table=Dormitory, force=True),
            pgm.CreatePolicy(
                table=Dormitory,
                name="dorm_tenant_iso",
                using=Dormitory.dormitory_id > 0,
                with_check=Dormitory.dormitory_id > 0,
                cmd=pgm.enums.PolicyCmd.ALL,
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m_rls,), schema="core", tables=reg)

    # 1. Clean check_drift with tables=reg reports in_sync=True
    clean = await pgm.check_drift(pg_db, schema="core", tables=reg)
    assert clean.in_sync

    # 2. plan_migration declaratively diffs live RLS/policies against the Python models
    teardown_plan = await pgm.plan_migration(pg_db, reg, schema="core", title="diff_rls")
    assert [op.op_kind for op in teardown_plan.ops] == ["drop_policy", "disable_rls"]
    assert teardown_plan.has_breaking

    # 3. Unrelated out-of-band drift on Region must NOT flag false-positive RLS drift on Dormitory
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table=Region,
            column=pgm.ColumnSnapshot(name="out_of_band_note", pg_type="text", nullable=True),
        ),
        schema="core",
    )
    report = await pgm.check_drift(pg_db, schema="core", tables=reg)
    assert not report.in_sync
    assert any(it.table == "region" for it in report.items)
    assert not any(it.kind in {"enable_rls", "create_policy"} for it in report.items), (
        f"False-positive RLS drift reported: {report.items}"
    )

    # Restore Region back to match the model, then tamper with RLS out-of-band
    await pgm.apply_ddl(
        pg_db,
        pgm.DropColumn(table=Region, column="out_of_band_note"),
        schema="core",
    )
    assert (await pgm.check_drift(pg_db, schema="core", tables=reg)).in_sync

    await pgm.apply_ddl(
        pg_db,
        pgm.DropPolicy(table=Dormitory, name="dorm_tenant_iso"),
        pgm.DisableRls(table=Dormitory),
        schema="core",
    )
    rls_drift = await pgm.check_drift(pg_db, schema="core", tables=reg)
    assert not rls_drift.in_sync
    assert rls_drift.items


async def test_typed_table_and_column_ops_execute_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pgm.sync_schema(pg_db, (Region, Dormitory), schema="core", title="init_core")

    typed_mig = pgm.Migration(
        version="20260703_aaaaaa",
        title="typed_column_ops",
        ops=(
            pgm.SetColumnDefault(table=Dormitory, column=Dormitory.name, default_sql="'Unnamed'"),
            pgm.DropColumnDefault(table=Dormitory, column=Dormitory.name),
            pgm.DropNotNull(table=Dormitory, column=Dormitory.name),
            pgm.SetNotNull(table=Dormitory, column=Dormitory.name),
            pgm.AnalyzeTable(table=Dormitory),
        ),
    )
    applied = await pgm.upgrade_schema(
        pg_db, (typed_mig,), schema="core", tables=(Region, Dormitory)
    )
    assert [r.version for r in applied] == ["20260703_aaaaaa"]
    assert (await pgm.check_drift(pg_db, schema="core", tables=(Region, Dormitory))).in_sync


async def test_create_policy_with_correlated_exists_subquery_live(pg_db: TestDB) -> None:
    await pg_db.drop_schema("ops", cascade=True)
    await pg_db.drop_schema("core", cascade=True)
    reg = pg.Registry(Region, Dormitory, RoomCategoryType, Room)
    await pg_db.create_all(reg)

    m_policy = pgm.Migration(
        version="20260704_aaaaaa",
        title="dormitory_subquery_rls",
        ops=(
            pgm.EnableRls(table=Dormitory, force=True),
            pgm.CreatePolicy(
                table=Dormitory,
                name="dorm_with_matching_room",
                using=pg.exists(
                    pg.select(Room).where(
                        Room.dormitory_id == Dormitory.dormitory_id,
                        Room.max_guests >= 2,
                    )
                ),
                cmd=pgm.enums.PolicyCmd.SELECT,
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m_policy,), schemas=("core", "ops"), tables=reg)

    live = await pgm.introspect_schema(pg_db, "core")
    pols = {p.name: p for p in live.tables["dormitory"].policies}
    assert "dorm_with_matching_room" in pols
    assert pols["dorm_with_matching_room"].cmd == pgm.enums.PolicyCmd.SELECT
    assert "EXISTS" in (pols["dorm_with_matching_room"].using_sql or "")

    # Verify policy enforces correlated EXISTS filtering live on PostgreSQL 19
    async with pg_db.transaction() as tx:
        region = await tx.one(
            pg.insert(Region).values(Region(code="R1", name="North")).returning(Region)
        )
        d_with_room = await tx.one(
            pg.insert(Dormitory)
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
            pg.insert(Dormitory)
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
            pg.insert(Room).values(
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
    ddl_cls = pg._pgdorm.RustCompiledDdl
    await pg_db._rust.execute_ddl(ddl_cls.create_role(role_name))
    await pg_db._rust.execute_ddl(ddl_cls.grant_schema("core", role_name, ["USAGE"]))
    await pg_db._rust.execute_ddl(ddl_cls.grant_schema("ops", role_name, ["USAGE"]))
    await pg_db._rust.execute_ddl(ddl_cls.grant_table("core", "dormitory", role_name, ["SELECT"]))
    await pg_db._rust.execute_ddl(ddl_cls.grant_table("ops", "room", role_name, ["SELECT"]))

    async with pg_db.transaction(role=pg.Role(role_name)) as tx:
        visible = await tx.all(pg.select(Dormitory))
        assert [d.name for d in visible] == ["Big Hall"]
