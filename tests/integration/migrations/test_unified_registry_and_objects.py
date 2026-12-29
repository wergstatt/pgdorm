"""Live PG 19 integration tests for unified pgd.Registry, RLS introspection, and CLI status."""

import json
import sys
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    BookingChannelType,
    BookingStatusType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    PaymentMethodType,
    Rate,
    RatePlan,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
    StayQuote,
)

pytestmark = pytest.mark.integration


def _dorm_registry() -> pgd.Registry:
    return pgd.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        PaymentMethodType,
        RatePlan,
        Rate,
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
    assert any("desk.rate_plan" in stmt for stmt in created)
    await pool.drop_all(reg)


async def test_unified_registry_sync_plan_and_drift(pg_db: TestDB) -> None:
    pool = pg_db
    for sch in ("desk", "ops", "core"):
        await pool.drop_schema(sch, cascade=True)
    reg = _dorm_registry()

    rec = await pgdm.sync_schema(pool, reg, title="init_unified_manifest")
    assert rec is not None

    plan_empty = await pgdm.plan_migration(pool, reg, title="noop_check")
    assert plan_empty.is_empty, f"Expected 0 ops, got {[op.op_kind for op in plan_empty.ops]}"
    drift = await pgdm.check_drift(pool, tables=reg)
    assert drift.in_sync, f"Unexpected drift: {drift.items}"


async def test_full_policy_snapshot_introspection_and_drop(pg_db: TestDB) -> None:
    pool = pg_db
    reg = pgd.Registry(Region, Dormitory)
    await pgdm.sync_schema(pool, reg, schema="core", title="init_core")

    m_rls = pgdm.Migration(
        version="20260501_000001",
        title="enable_rls_and_policies",
        ops=(
            pgdm.EnableRls(table=Dormitory, force=False),
            pgdm.ForceRls(table=Dormitory, force=True),
            pgdm.CreatePolicy(
                table=Dormitory,
                name="dorm_select_restrictive",
                using=Dormitory.dormitory_id > 0,
                cmd="SELECT",
                permissive=False,
            ),
            pgdm.CreatePolicy(
                table=Dormitory,
                name="dorm_insert_check",
                with_check=Dormitory.dormitory_id > 0,
                cmd="INSERT",
                permissive=True,
            ),
        ),
    )
    await pgdm.upgrade_schema(pool, (m_rls,), schema="core", tables=reg)

    live = await pgdm.introspect_schema(pool, "core")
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

    m_drop_pol = pgdm.Migration(
        version="20260501_000002",
        title="drop_select_policy",
        ops=(pgdm.DropPolicy(table=Dormitory, name="dorm_select_restrictive"),),
    )
    await pgdm.upgrade_schema(
        pool,
        (m_rls, m_drop_pol),
        schema="core",
        tables=reg,
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    after_drop = await pgdm.introspect_schema(pool, "core")
    assert {p.name for p in after_drop.tables["dormitory"].policies} == {"dorm_insert_check"}


async def test_single_non_public_schema_sync_creates_missing_schema(pg_db: TestDB) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)
    # Schema `core` does not exist yet in the scratch database
    rec = await pgdm.sync_schema(pool, (Region,), schema="core", title="create_single_non_public")
    assert rec is not None
    assert (await pgdm.check_drift(pool, tables=(Region,), schema="core")).in_sync


async def test_unpinned_baseline_rejects_pre_baseline_migrations_live(pg_db: TestDB) -> None:
    pool = pg_db
    await pool.create_all(Region)
    await pgdm.baseline_schema(pool, (Region,), schema="core", title="baseline_core")

    m_pre = pgdm.Migration(version="20200101_000001", title="ancient", ops=())
    with pytest.raises(pgdm.HistoryDivergenceError, match="sorts <= baseline version"):
        await pgdm.upgrade_schema(pool, (m_pre,), schema="core", tables=(Region,))


async def test_cli_status_reports_pending_and_checksum_mismatch(
    pg_db: TestDB, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)
    mig_dir = tmp_path / "status_migs"
    mig_dir.mkdir()
    desired = pgdm.snapshot_from_tables(Region, schema="core")
    m1_ops = pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", tables={}), desired)
    m1 = pgdm.Migration(version="20260501_000001", title="init_region", ops=m1_ops)
    m2 = pgdm.Migration(version="20260501_000002", title="noop_second", ops=())
    p1 = pgdm.compile_plan(m1.ops, schema="core", version=m1.version, title=m1.title)
    p2 = pgdm.compile_plan(m2.ops, schema="core", version=m2.version, title=m2.title)
    (mig_dir / f"{m1.slug}.py").write_text(pgdm.render_python_migration(p1), encoding="utf-8")
    (mig_dir / f"{m2.slug}.py").write_text(pgdm.render_python_migration(p2), encoding="utf-8")

    await pgdm.upgrade_schema(pool, (m1,), schema="core", tables=(Region,))

    app_file = tmp_path / "status_app.py"
    app_file.write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n"
        f"APP = pgdm.MigrationApp(pgd.Registry(Region), migrations_dir=Path({str(mig_dir)!r}))\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc = await pgdm.run_cli(["status", "--app", "status_app:APP", "--dsn", pg_db.dsn, "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["pending_migrations"] == [m2.version]
        assert payload["checksum_mismatches"] == []

        # Tamper with applied m1 locally -> checksum_mismatches reported & exit code 2
        tampered = pgdm.compile_plan(
            (*m1.ops, pgdm.AnalyzeTable(table="core.region")),
            schema="core",
            version=m1.version,
            title=m1.title,
        )
        (mig_dir / f"{m1.slug}.py").write_text(
            pgdm.render_python_migration(tampered), encoding="utf-8"
        )
        rc_bad = await pgdm.run_cli(
            ["status", "--app", "status_app:APP", "--dsn", pg_db.dsn, "--json"]
        )
        assert rc_bad == 2
        bad_payload = json.loads(capsys.readouterr().out)
        assert bad_payload["checksum_mismatches"] == [m1.version]
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("status_app", None)


async def test_registry_mixed_args_and_named_policy_roles(pg_db: TestDB) -> None:
    pool = pg_db
    await pool.drop_schema("core", cascade=True)

    # 1. Mixing Registry and individual Table arguments composes cleanly in create_all
    created = await pool.create_all(pgd.Registry(Region), Dormitory)
    assert any("core.region" in s for s in created)
    assert any("core.dormitory" in s for s in created)

    # 2. Introspecting an RLS policy targeting a named PG role resolves role OIDs via PgRoles
    m_pol = pgdm.Migration(
        version="20260502_000001",
        title="named_role_policy",
        ops=(
            pgdm.EnableRls(table=Region),
            pgdm.CreatePolicy(
                table=Region,
                name="region_named_role",
                cmd="SELECT",
                roles=("postgres",),
                using=pgd.lit(True),
            ),
        ),
    )
    await pgdm.upgrade_schema(pool, (m_pol,), schema="core")
    live = await pgdm.introspect_schema(pool, "core")
    pol = next(p for p in live.tables["region"].policies if p.name == "region_named_role")
    assert pol.roles == ("postgres",)


async def test_multischema_upgrade_chain_infers_full_boundary_without_tables(
    pg_db: TestDB,
) -> None:
    for sch in ("desk", "ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    v1_tables = (
        Region,
        Dormitory,
        RoomCategoryType,
        SpeciesType,
        LoyaltyTierType,
        Room,
        Guest,
        RatePlan,
    )
    v2_tables = (*v1_tables, StayQuote)
    v1_snap = pgdm.snapshot_from_tables(*v1_tables, schema="core")
    v2_snap = pgdm.snapshot_from_tables(*v2_tables, schema="core")

    m1 = pgdm.Migration(
        version="20260601_000001",
        title="init_three_schemas",
        ops=pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", schemas=(), tables={}), v1_snap),
    )
    m2 = pgdm.Migration(
        version="20260601_000002",
        title="add_desk_stay_quote",
        ops=pgdm.diff_snapshots(v1_snap, v2_snap),
    )
    # Verify m2 touches only `desk` (while referencing `core.dormitory` via FK).
    assert any(
        isinstance(op, pgdm.CreateTable)
        and op.table.schema == "desk"
        and op.table.name == "stay_quote"
        for op in m2.ops
    )
    assert not any(
        (isinstance(op, pgdm.CreateSchema) and op.schema in ("core", "ops"))
        or (isinstance(op, pgdm.CreateTable) and op.table.schema in ("core", "ops"))
        for op in m2.ops
    )

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        applied1 = await pgdm.upgrade_schema(pool, [m1])
        assert [r.version for r in applied1] == [m1.version]

        # Full-chain schema inference keeps `core` and `ops` in managed_schemas even with tables=().
        applied2 = await pgdm.upgrade_schema(pool, [m1, m2])
        assert [r.version for r in applied2] == [m2.version]

        desk_live = await pgdm.introspect_schema(pool, "desk")
        assert "stay_quote" in desk_live.tables
        assert (await pgdm.check_drift(pool, tables=pgd.Registry(*v2_tables))).in_sync

        # Explicit schemas= override on upgrade_schema enforces closed-world FK boundaries.
        m3_outward = pgdm.Migration(
            version="20260601_000003",
            title="noop_outward_check",
            ops=(),
        )
        with pytest.raises(pgdm.MigrationError, match=r"OUTWARD|cross-boundary|boundary"):
            await pgdm.upgrade_schema(pool, [m1, m2, m3_outward], schema="desk", schemas=("desk",))


async def test_non_public_schema_upgrade_without_search_path(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)

    v1_snap = pgdm.snapshot_from_tables(Region, schema="core")
    m1 = pgdm.Migration(
        version="20260602_000001",
        title="init_core_region",
        ops=pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", tables={}), v1_snap),
    )
    # Unqualified table name in v2 must resolve to inferred target_schema='core', not 'public'.
    m2 = pgdm.Migration(
        version="20260602_000002",
        title="add_region_notes",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="notes", pg_type="text", nullable=True),
            ),
        ),
    )

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        assert len(await pgdm.upgrade_schema(pool, [m1])) == 1
        assert len(await pgdm.upgrade_schema(pool, [m1, m2])) == 1

        live = await pgdm.introspect_schema(pool, "core")
        assert "notes" in live.tables["region"].column_map()


async def test_non_public_sync_plan_baseline_and_schemas_parity_without_search_path(
    pg_db: TestDB,
) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        plan0 = await pgdm.plan_migration(pool, reg, title="plan_no_sp")
        assert not plan0.is_empty

        # Explicit schemas= parity on sync_schema without search_path
        rec = await pgdm.sync_schema(pool, reg, schemas=("core", "ops"), title="sync_no_sp")
        assert rec is not None
        assert rec.target_schema == "core"
        assert (await pgdm.plan_migration(pool, reg)).is_empty
        assert (await pgdm.check_drift(pool, tables=reg)).in_sync

        # Explicit schemas=("ops",) on sync_schema rejects outward FK to core.dormitory
        with pytest.raises(pgdm.MigrationError, match=r"OUTWARD|boundary"):
            await pgdm.sync_schema(pool, (Room,), schemas=("ops",), title="reject_outward")


async def test_non_public_baseline_without_search_path(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_all(Region)

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        rec = await pgdm.baseline_schema(pool, (Region,), schemas=("core",), title="base_core")
        assert rec.target_schema == "core"
        assert rec.migration_mode_type_id is pgdm.MigrationMode.BASELINE
        assert (await pgdm.check_drift(pool, tables=(Region,))).in_sync


async def test_migration_app_async_plan_upgrade_and_drift(pg_db: TestDB) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    snap = pgdm.snapshot_from_tables(reg, schema="core")
    m1 = pgdm.Migration(
        version="20260603_000001",
        title="init_core_ops",
        ops=pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", schemas=(), tables={}), snap),
    )
    m2 = pgdm.Migration(
        version="20260603_000002",
        title="add_region_notes",
        ops=(
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="notes", pg_type="text", nullable=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(reg, migrations=(m1,))

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        plan0 = await app.plan(pool, title="app_plan_initial")
        assert not plan0.is_empty

        # Default upgrade() uses app.migrations
        applied1 = await app.upgrade(pool)
        assert [r.version for r in applied1] == [m1.version]
        assert (await app.check_drift(pool)).in_sync
        assert (await app.plan(pool)).is_empty

        # Explicit migrations= override on app.upgrade()
        applied2 = await app.upgrade(pool, migrations=(m1, m2))
        assert [r.version for r in applied2] == [m2.version]
        live_core = await pgdm.introspect_schema(pool, "core")
        assert "notes" in live_core.tables["region"].column_map()


async def test_migration_app_async_sync_and_baseline(pg_db: TestDB) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    app = pgdm.MigrationApp(reg)

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        rec = await app.sync(pool, title="app_sync_initial")
        assert rec is not None
        assert (await app.check_drift(pool)).in_sync
        assert await app.sync(pool, title="app_sync_noop") is None


async def test_migration_app_async_baseline(pg_db: TestDB) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    await pg_db.create_all(reg)
    app = pgdm.MigrationApp(reg)

    async with await pgd.Pool.connect(pg_db.dsn, max_size=2) as pool:
        assert pool.search_path is None
        rec = await app.baseline(pool, title="app_baseline_initial")
        assert rec.migration_mode_type_id is pgdm.MigrationMode.BASELINE
        assert (await app.check_drift(pool)).in_sync


async def test_migration_app_disk_discovery_upgrade_flags_and_baseline_as_of_str(
    pg_db: TestDB, tmp_path: Path
) -> None:
    await pg_db.drop_schema("core", cascade=True)

    mig_dir = tmp_path / "app_migs"
    mig_dir.mkdir()
    reg = pgd.Registry(Region)
    snap = pgdm.snapshot_from_tables(reg, schema="core")
    p1 = pgdm.compile_plan(
        pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", tables={}), snap),
        schema="core",
        version="20260604_000001",
        title="init_region",
    )
    p2 = pgdm.compile_plan(
        (
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="notes", pg_type="text", nullable=True),
            ),
        ),
        schema="core",
        version="20260604_000002",
        title="add_notes",
    )
    (mig_dir / f"{p1.slug}.py").write_text(pgdm.render_python_migration(p1), encoding="utf-8")
    (mig_dir / f"{p2.slug}.py").write_text(pgdm.render_python_migration(p2), encoding="utf-8")

    app = pgdm.MigrationApp(reg, migrations_dir=mig_dir)

    # Explicit migrations=() must NOT fall back to disk discovery
    assert await app.upgrade(pg_db, migrations=()) == []
    assert "region" not in (await pgdm.introspect_schema(pg_db, "core")).tables

    # Default upgrade() auto-discovers from migrations_dir and applies m1 + m2
    applied = await app.upgrade(pg_db)
    assert [r.version for r in applied] == ["20260604_000001", "20260604_000002"]

    # allow_newer_migrations=True lets an older image (only m1) succeed without divergence
    m1_only = app.resolve_migrations()[0]
    assert (
        await app.upgrade(
            pg_db,
            migrations=(m1_only,),
            policy=pgdm.MigrationPolicy(allow_newer_migrations=True),
        )
        == []
    )

    # verify_checksums=False bypasses checksum mismatch cleanly
    m2_tampered = pgdm.Migration(
        version="20260604_000002",
        title="add_notes",
        ops=(pgdm.AnalyzeTable(table="core.region"),),
    )
    with pytest.raises(pgdm.ChecksumMismatchError):
        await app.upgrade(pg_db, migrations=(m1_only, m2_tampered))
    assert (
        await app.upgrade(
            pg_db,
            migrations=(m1_only, m2_tampered),
            policy=pgdm.MigrationPolicy(verify_checksums=False),
        )
        == []
    )

    # Fresh schema: baseline(as_of="<version>") resolves via resolve_migrations()
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.execute(
        pgd.delete(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
    )
    await pg_db.create_all(reg)

    with pytest.raises(pgdm.HistoryDivergenceError, match=r"not found in app\.migrations"):
        await app.baseline(pg_db, as_of="20990101_999999")

    base = await app.baseline(pg_db, as_of="20260604_000001")
    assert base.migration_mode_type_id is pgdm.MigrationMode.BASELINE
    assert base.version == "20260604_000001"

    # Subsequent upgrade() skips pre-baseline m1 and applies only m2
    post = await app.upgrade(pg_db)
    assert [r.version for r in post] == ["20260604_000002"]


async def test_baseline_schema_enforces_closed_world_fk_closure(pg_db: TestDB) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(Region, Dormitory, RoomCategoryType, Room)
    await pg_db.create_all(reg)

    # 1. Outward cross-boundary FK from ops.room -> core.dormitory rejected before writing BASELINE
    with pytest.raises(pgdm.MigrationError, match=r"OUTWARD|Closed-world FK boundary"):
        await pgdm.baseline_schema(pg_db, (Room,), schema="ops", schemas=("ops",))
    assert await pgdm.migration_history(pg_db, schema="ops") == []

    # 2. Inward cross-boundary FK from unmanaged ops.room -> managed core.dormitory rejected
    with pytest.raises(pgdm.MigrationError, match=r"INWARD|Closed-world FK boundary"):
        await pgdm.baseline_schema(pg_db, schema="core", schemas=("core",))
    assert await pgdm.migration_history(pg_db, schema="core") == []

    # 3. Complete closed-world schema boundary succeeds cleanly
    rec = await pgdm.baseline_schema(
        pg_db, reg, schema="core", schemas=("core", "ops"), title="closed_world_base"
    )
    assert rec.migration_mode_type_id is pgdm.MigrationMode.BASELINE
    assert rec.managed_schemas == ["core", "ops"]
    assert (await pgdm.check_drift(pg_db, schema="core", tables=reg)).in_sync


def test_migration_app_rejects_string_migrations_dir() -> None:
    reg = pgd.Registry(Region)
    bad_dir: object = "migs"
    with pytest.raises(TypeError, match=r"pathlib\.Path.*str"):
        pgdm.MigrationApp(reg, migrations_dir=bad_dir)  # ty: ignore[invalid-argument-type]

    app = pgdm.MigrationApp(reg)
    with pytest.raises(TypeError, match=r"pathlib\.Path.*str"):
        app.resolve_migrations(bad_dir)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"pathlib\.Path.*str"):
        app._resolve_plan_migrations(bad_dir)  # ty: ignore[invalid-argument-type]
