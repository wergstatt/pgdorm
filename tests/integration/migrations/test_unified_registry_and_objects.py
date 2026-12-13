"""Live PG 19 integration tests for unified pg.Registry, programmable objects, RLS, and CLI."""

import json
import sys
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    BookingChannelType,
    BookingStatusType,
    Dormitory,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    LoyaltyTierType,
    Payment,
    PaymentMethodType,
    Rate,
    RatePlan,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
    immutable_unaccent,
    nightly_price,
)

pytestmark = pytest.mark.integration


def _dorm_registry() -> pg.Registry:
    return pg.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        PaymentMethodType,
        Guest,
        Booking,
        RatePlan,
        Rate,
        Payment,
        views=(DormitoryHeadcount, DormitoryRevenue),
        routines=(immutable_unaccent, nightly_price),
    )


async def test_pool_create_all_and_drop_all_with_unified_registry(pg_db: TestDB) -> None:
    pool = pg_db
    for sch in ("desk", "ops", "core"):
        await pool.drop_schema(sch, cascade=True)
    reg = _dorm_registry()

    with pytest.raises(TypeError, match="bare tuple"):
        await pool.create_all((Region, Dormitory))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="bare list"):
        await pool.drop_all([Region])  # ty: ignore[invalid-argument-type]

    created = await pool.create_all(reg)
    assert any("core.dormitory" in stmt for stmt in created)
    assert any("desk.booking" in stmt for stmt in created)

    # Verify views, materialized views, and routines exist and execute in live PG
    headcounts = await pool.all(pg.select(DormitoryHeadcount))
    assert headcounts == []
    revenues = await pool.all(pg.select(DormitoryRevenue))
    assert revenues == []
    fn_res = await pool.one(pg.select_expr(immutable_unaccent("Éléphant")))
    assert fn_res[0] == "Elephant"

    await pool.drop_all(reg)


async def test_unified_programmable_objects_sync_plan_drift_and_rollback(pg_db: TestDB) -> None:
    pool = pg_db
    for sch in ("desk", "ops", "core"):
        await pool.drop_schema(sch, cascade=True)
    reg = _dorm_registry()

    rec = await pgm.sync_schema(pool, reg, title="init_unified_manifest")
    assert rec is not None

    # Second plan and drift check MUST be clean (canonicalized views/functions/triggers match live)
    plan_empty = await pgm.plan_migration(pool, reg, title="noop_check")
    assert plan_empty.is_empty, f"Expected 0 ops, got {[op.op_kind for op in plan_empty.ops]}"
    drift = await pgm.check_drift(pool, tables=reg)
    assert drift.in_sync, f"Unexpected drift: {drift.items}"

    # Remove a view + routine -> sync drops them -> rollback restores them
    reduced = pg.Registry(
        *reg.tables,
        views=(DormitoryHeadcount,),
        routines=(immutable_unaccent,),
    )
    drop_rec = await pgm.sync_schema(
        pool, reduced, title="drop_matview_and_fn", allow_destructive=True
    )
    assert drop_rec is not None
    assert (await pgm.check_drift(pool, tables=reduced)).in_sync

    rolled = await pgm.rollback_schema(
        pool, steps=1, options=pgm.RollbackOptions(tables=reg.tables)
    )
    assert len(rolled) == 1
    assert (await pgm.check_drift(pool, tables=reg)).in_sync


async def test_full_policy_snapshot_introspection_and_reversible_drops(pg_db: TestDB) -> None:
    pool = pg_db
    reg = pg.Registry(Region, Dormitory)
    await pgm.sync_schema(pool, reg, schema="core", title="init_core")

    m_rls = pgm.Migration(
        version="20260501_000001",
        title="enable_rls_and_policies",
        ops=(
            pgm.EnableRls(table="core.dormitory", force=True),
            pgm.CreatePolicy(
                table="core.dormitory",
                name="dorm_select_restrictive",
                using_sql="dormitory_id > 0",
                cmd="SELECT",
                permissive=False,
            ),
            pgm.CreatePolicy(
                table="core.dormitory",
                name="dorm_insert_check",
                with_check_sql="dormitory_id > 0",
                cmd="INSERT",
                permissive=True,
            ),
        ),
    )
    await pgm.upgrade_schema(pool, (m_rls,), schema="core", tables=reg)

    live = await pgm.introspect_schema(pool, "core")
    dorm_tbl = live.tables["dormitory"]
    assert dorm_tbl.rls_enabled is True
    assert dorm_tbl.rls_forced is True
    pols = {p.name: p for p in dorm_tbl.policies}
    assert set(pols) == {"dorm_select_restrictive", "dorm_insert_check"}
    assert pols["dorm_select_restrictive"].permissive is False
    assert pols["dorm_select_restrictive"].cmd == "SELECT"
    assert pols["dorm_select_restrictive"].using_sql is not None
    assert pols["dorm_insert_check"].cmd == "INSERT"
    assert pols["dorm_insert_check"].with_check_sql is not None

    # DropPolicy is now reversible!
    m_drop_pol = pgm.Migration(
        version="20260501_000002",
        title="drop_select_policy",
        ops=(pgm.DropPolicy(table="core.dormitory", name="dorm_select_restrictive"),),
    )
    await pgm.upgrade_schema(
        pool, (m_rls, m_drop_pol), schema="core", tables=reg, allow_breaking=True
    )
    after_drop = await pgm.introspect_schema(pool, "core")
    assert {p.name for p in after_drop.tables["dormitory"].policies} == {"dorm_insert_check"}

    await pgm.rollback_schema(
        pool, schema="core", steps=1, options=pgm.RollbackOptions(tables=reg.tables)
    )
    restored = await pgm.introspect_schema(pool, "core")
    assert {p.name for p in restored.tables["dormitory"].policies} == {
        "dorm_select_restrictive",
        "dorm_insert_check",
    }

    # DropTable on an RLS table is also reversible!
    m_drop_tbl = pgm.Migration(
        version="20260501_000003",
        title="drop_rls_table",
        ops=(pgm.DropTable(table="core.dormitory"),),
    )
    await pgm.upgrade_schema(
        pool,
        (m_rls, m_drop_pol, m_drop_tbl),
        schema="core",
        tables=reg,
        allow_breaking=True,
        allow_destructive=True,
    )
    assert "dormitory" not in (await pgm.introspect_schema(pool, "core")).tables

    await pgm.rollback_schema(
        pool, schema="core", steps=1, options=pgm.RollbackOptions(tables=reg.tables)
    )
    recreated = (await pgm.introspect_schema(pool, "core")).tables["dormitory"]
    assert recreated.rls_enabled is True
    assert recreated.rls_forced is True
    assert {p.name for p in recreated.policies} == {"dorm_insert_check"}


async def test_single_non_public_schema_sync_creates_missing_schema(pg_db: TestDB) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)
    # Schema `core` does not exist yet in the scratch database
    rec = await pgm.sync_schema(pool, (Region,), schema="core", title="create_single_non_public")
    assert rec is not None
    assert (await pgm.check_drift(pool, tables=(Region,), schema="core")).in_sync


async def test_unpinned_baseline_rejects_pre_baseline_migrations_live(pg_db: TestDB) -> None:
    pool = pg_db
    await pool.create_all(Region)
    await pgm.baseline_schema(pool, (Region,), schema="core", title="adopted")

    m_pre = pgm.Migration(version="20200101_000001", title="ancient", ops=())
    with pytest.raises(pgm.HistoryDivergenceError, match="sorts <= baseline version"):
        await pgm.upgrade_schema(pool, (m_pre,), schema="core", tables=(Region,))


async def test_cli_status_reports_pending_and_checksum_mismatch(
    pg_db: TestDB, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)
    mig_dir = tmp_path / "status_migs"
    mig_dir.mkdir()
    desired = pgm.snapshot_from_tables(Region, schema="core")
    m1_ops = pgm.diff_snapshots(pgm.SchemaSnapshot(schema="core", tables={}), desired)
    m1 = pgm.Migration(version="20260501_000001", title="init_region", ops=m1_ops)
    m2 = pgm.Migration(version="20260501_000002", title="noop_second", ops=())
    p1 = pgm.compile_plan(m1.ops, schema="core", version=m1.version, title=m1.title)
    p2 = pgm.compile_plan(m2.ops, schema="core", version=m2.version, title=m2.title)
    (mig_dir / f"{m1.slug}.py").write_text(pgm.render_python_migration(p1), encoding="utf-8")
    (mig_dir / f"{m2.slug}.py").write_text(pgm.render_python_migration(p2), encoding="utf-8")

    await pgm.upgrade_schema(pool, (m1,), schema="core", tables=(Region,))

    app_file = tmp_path / "status_app.py"
    app_file.write_text(
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n"
        "from tests.test_support.dorm import Region\n"
        f"APP = pgm.MigrationApp(pg.Registry(Region), migrations_dir={str(mig_dir)!r})\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc = await pgm.run_cli(["status", "--app", "status_app:APP", "--dsn", pg_db.dsn, "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["pending_migrations"] == [m2.version]
        assert payload["checksum_mismatches"] == []

        # Tamper with applied m1 locally -> checksum_mismatches reported & exit code 2
        tampered = pgm.compile_plan(
            (*m1.ops, pgm.AnalyzeTable(table="core.region")),
            schema="core",
            version=m1.version,
            title=m1.title,
        )
        (mig_dir / f"{m1.slug}.py").write_text(
            pgm.render_python_migration(tampered), encoding="utf-8"
        )
        rc_bad = await pgm.run_cli(
            ["status", "--app", "status_app:APP", "--dsn", pg_db.dsn, "--json"]
        )
        assert rc_bad == 2
        bad_payload = json.loads(capsys.readouterr().out)
        assert bad_payload["checksum_mismatches"] == [m1.version]
    finally:
        sys.path.remove(str(tmp_path))


async def test_registry_legacy_routines_mixed_args_and_named_policy_roles(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)

    # 1. Mixing Registry and individual Table arguments raises TypeError
    with pytest.raises(TypeError, match="not both"):
        await pool.create_all(pg.Registry(Region), Dormitory)

    # 2. Registry with LegacyRoutines (and a custom no-op RoutineSpec) runs through create_all
    sql_path = tmp_path / "legacy_helper.sql"
    sql_path.write_text(
        "CREATE OR REPLACE FUNCTION core.legacy_one() RETURNS integer "
        "LANGUAGE sql IMMUTABLE AS $$ SELECT 1 $$;",
        encoding="utf-8",
    )

    class _NoopRoutine:
        name = "noop"

        def to_ddl(self) -> object:
            return None

    reg = pg.Registry(Region, routines=(pgm.legacy_routines(sql_path), _NoopRoutine()))
    await pool.create_all(reg)
    (val,) = await pool.one(pg.select_expr(pg.func("core.legacy_one", returns=int)))
    assert val == 1

    # 3. Introspecting an RLS policy targeting a named PG role resolves role OIDs via PgRoles
    m_pol = pgm.Migration(
        version="20260502_000001",
        title="named_role_policy",
        ops=(
            pgm.EnableRls(table="core.region"),
            pgm.CreatePolicy(
                table="core.region",
                name="region_named_role",
                cmd="SELECT",
                roles=("postgres",),
                using_sql="true",
            ),
        ),
    )
    await pgm.upgrade_schema(pool, (m_pol,), schema="core")
    live = await pgm.introspect_schema(pool, "core")
    pol = next(p for p in live.tables["region"].policies if p.name == "region_named_role")
    assert pol.roles == ("postgres",)
