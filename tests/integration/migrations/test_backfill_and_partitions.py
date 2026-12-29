"""Live PG 19 tests for RunPython(atomic=False), backfill_batches, roundtrip, and partitions."""

import asyncio
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import (
    DoorEvent,
    DoorEventDefault,
    Dormitory,
    Guest,
    KeycardIssue,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategoryType,
    SecurityAlert,
    SecurityShift,
    SpeciesType,
)

pytestmark = pytest.mark.integration


async def test_run_python_non_atomic_lease_renewal_and_backfill_batches_resumability(
    pg_db: TestDB,
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    reg = pgd.Registry(Region)
    desired = pgdm.snapshot_from_tables(reg, schema="core")
    init_ops = pgdm.diff_snapshots(pgdm.SchemaSnapshot(schema="core", tables={}), desired)
    m1 = pgdm.Migration(version="20260601_000001", title="init_region", ops=init_ops)
    await pgdm.upgrade_schema(pg_db, (m1,), schema="core", tables=reg)

    await pg_db.execute(
        pgd.insert_many(
            Region,
            [{"code": f"R{i:02d}", "name": "PENDING"} for i in range(1, 8)],
            by_name=True,
        )
    )

    # Validation guards on backfill_batches
    with pytest.raises(ValueError, match="batch_size must be >= 1"):
        await pgdm.backfill_batches(
            pg_db,
            Region,
            where=Region.name == "PENDING",
            values={Region.name: "DONE"},
            batch_size=0,
        )
    with pytest.raises(ValueError, match="max_batches must be >= 1"):
        await pgdm.backfill_batches(
            pg_db,
            Region,
            where=Region.name == "PENDING",
            values={Region.name: "DONE"},
            max_batches=0,
        )
    with pytest.raises(pgdm.MigrationError, match="non-empty"):
        await pgdm.backfill_batches(pg_db, Region, where=Region.name == "PENDING", values={})
    with pytest.raises(pgdm.MigrationError, match="Unknown column"):
        await pgdm.backfill_batches(
            pg_db, Region, where=Region.name == "PENDING", values={"no_such_col": "x"}
        )
    with pytest.raises(pgdm.MigrationError, match="single-column primary key"):
        await pgdm.backfill_batches(
            pg_db,
            SecurityAlert,
            where=SecurityAlert.message == "x",
            values={SecurityAlert.message: "y"},
        )

    # Deterministic partial backfill via max_batches=1, then resume via RunPython(atomic=False)
    async with pg_db.trace() as tr_partial:
        partial = await pgdm.backfill_batches(
            pg_db,
            Region,
            where=Region.name == "PENDING",
            values={Region.name: "BACKFILLED"},
            batch_size=2,
            max_batches=1,
        )
    assert partial == 2
    assert tr_partial.rtts == 1

    observed_leases: list[datetime] = []

    async def _finish_backfill(pool: pgd.Pool) -> None:
        assert isinstance(pool, pgd.Pool)
        before_row = await pool.one(
            pgd.select(pgdm.MigrationRecord)
            .columns(pgdm.MigrationRecord.lease_expires_at)
            .where(pgdm.MigrationRecord.migration_status_type_id == pgdm.MigrationStatus.RUNNING)
        )
        assert isinstance(before_row[0], datetime)
        observed_leases.append(before_row[0])
        await asyncio.sleep(0.02)
        async with pool.trace() as tr_leased:
            updated = await pgdm.backfill_batches(
                pool,
                Region,
                where=Region.name == "PENDING",
                values={"name": "BACKFILLED"},
                batch_size=2,
            )
        assert updated == 5
        # 3 non-empty batches (2+2+1) + 1 terminal empty batch = 4 RTTs (lease renewal fused!)
        assert tr_leased.rtts == 4
        after_row = await pool.one(
            pgd.select(pgdm.MigrationRecord)
            .columns(pgdm.MigrationRecord.lease_expires_at)
            .where(pgdm.MigrationRecord.migration_status_type_id == pgdm.MigrationStatus.RUNNING)
        )
        assert isinstance(after_row[0], datetime)
        observed_leases.append(after_row[0])

    non_tx_op = pgdm.RunPython(name="finish_region_backfill", fn=_finish_backfill, atomic=False)
    # Non-atomic RunPython inside a Transaction must fail closed
    non_tx_step = pgdm.compile_plan((non_tx_op,), schema="core").steps[0]
    async with pg_db.transaction() as tx:
        with pytest.raises(pgdm.MigrationError, match="requires a Pool"):
            await pgdm.execute_step(tx, non_tx_step)

    m2 = pgdm.Migration(version="20260601_000002", title="backfill_regions", ops=(non_tx_op,))
    await pgdm.upgrade_schema(pg_db, (m1, m2), schema="core", tables=reg)
    assert len(observed_leases) == 2
    assert observed_leases[1] > observed_leases[0]

    # Idempotent re-run updates 0 rows in 1 RTT
    async with pg_db.trace() as tr_empty:
        again = await pgdm.backfill_batches(
            pg_db,
            Region,
            where=Region.name == "PENDING",
            values={Region.name: "BACKFILLED"},
            batch_size=2,
        )
    assert again == 0
    assert tr_empty.rtts == 1
    remaining = await pg_db.all(pgd.select(Region).where(Region.name != "BACKFILLED"))
    assert remaining == []

    # Keyset cursor advances cleanly even when `where=None` (non-invalidating update)
    async with pg_db.trace() as tr_all:
        touched = await pgdm.backfill_batches(
            pg_db,
            Region,
            where=None,
            values={Region.name: pgd.func("concat", Region.name, "!", returns=str)},
            batch_size=3,
        )
    assert touched == 7
    # 3 non-empty batches (3+3+1) + 1 terminal empty batch = 4 RTTs, each row updated once!
    assert tr_all.rtts == 4
    names = sorted(r.name for r in await pg_db.all(pgd.select(Region)))
    assert names == ["BACKFILLED!"] * 7

    # Empty table with where=None exits in 1 RTT with 0 updates
    await pg_db.execute(
        pgd.delete(Region).allow_full_table(reason="test empty-table where=None backfill")
    )
    async with pg_db.trace() as tr_none_empty:
        zero = await pgdm.backfill_batches(
            pg_db,
            Region,
            where=None,
            values={Region.name: pgd.func("concat", Region.name, "!", returns=str)},
            batch_size=3,
        )
    assert zero == 0
    assert tr_none_empty.rtts == 1


async def test_backfill_batches_retries_55p03_without_skipping_rows(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_all(Region)
    inserted = await pg_db.all(
        pgd.insert_many(
            Region,
            [{"code": f"L{i:02d}", "name": "TODO"} for i in range(1, 7)],
            by_name=True,
        ).returning(Region.region_id)
    )
    target_pk = inserted[1][0]

    # Hold a row lock on row #2 across the first 55P03 lock_timeout, then release it cleanly
    lock_acquired = asyncio.Event()

    async def _hold_row_lock() -> None:
        async with pg_db.transaction() as tx:
            await tx.one(pgd.select(Region).where(Region.region_id == target_pk).for_update())
            lock_acquired.set()
            await asyncio.sleep(0.12)

    blocker = asyncio.create_task(_hold_row_lock())
    await lock_acquired.wait()
    updated = await pgdm.backfill_batches(
        pg_db,
        Region,
        where=Region.name == "TODO",
        values={Region.name: "LOCK_SAFE"},
        batch_size=3,
        lock_timeout="40ms",
    )
    await blocker
    # Zero skipped rows: all 6 rows updated after retry!
    assert updated == 6
    rows = await pg_db.all(pgd.select(Region).where(Region.name == "LOCK_SAFE"))
    assert len(rows) == 6

    # Exhausting 55P03 retries raises LockNotAvailableError
    await pg_db.execute(
        pgd.update(Region).set(name="STILL_LOCKED").where(Region.name == "LOCK_SAFE")
    )
    lock2 = asyncio.Event()
    release2 = asyncio.Event()

    async def _hold_long_lock() -> None:
        async with pg_db.transaction() as tx:
            await tx.one(pgd.select(Region).where(Region.region_id == target_pk).for_update())
            lock2.set()
            await release2.wait()

    blocker2 = asyncio.create_task(_hold_long_lock())
    await lock2.wait()
    try:
        with pytest.raises(pgd.errors.LockNotAvailableError):
            await pgdm.backfill_batches(
                pg_db,
                Region,
                where=Region.name == "STILL_LOCKED",
                values={Region.name: "NEVER"},
                batch_size=3,
                lock_timeout="15ms",
            )
    finally:
        release2.set()
        await blocker2


async def test_upgrade_to_version_cli(pg_db: TestDB, tmp_path: Path) -> None:
    await pg_db.drop_schema("core", cascade=True)
    reg = pgd.Registry(Region, Dormitory)
    s_empty = pgdm.SchemaSnapshot(schema="core", tables={})
    s_m1 = pgdm.snapshot_from_tables(Region, schema="core")
    s_m2 = pgdm.snapshot_from_tables(reg, schema="core")

    m1 = pgdm.Migration(
        version="20260603_000001",
        title="create_region",
        ops=pgdm.diff_snapshots(s_empty, s_m1),
    )
    m2 = pgdm.Migration(
        version="20260603_000002",
        title="create_dormitory",
        ops=pgdm.diff_snapshots(s_m1, s_m2),
    )
    m3 = pgdm.Migration(
        version="20260603_000003",
        title="analyze_dormitory",
        ops=(pgdm.AnalyzeTable(table="core.dormitory"),),
    )

    with pytest.raises(pgdm.MigrationError, match="Unknown target migration version"):
        await pgdm.upgrade_schema(
            pg_db, (m1, m2, m3), schema="core", tables=reg, to="20990101_000001"
        )

    # Upgrade only through m1 (`to=m1.version`)
    applied_1 = await pgdm.upgrade_schema(
        pg_db, (m1, m2, m3), schema="core", tables=reg, to=m1.version
    )
    assert [r.version for r in applied_1] == [m1.version]

    # CLI `migration upgrade --to m2.version` applies only m2
    mig_dir = tmp_path / "to_migs"
    mig_dir.mkdir()
    for m in (m1, m2, m3):
        plan = pgdm.compile_plan(m.ops, schema="core", version=m.version, title=m.title)
        (mig_dir / f"{m.slug}.py").write_text(pgdm.render_python_migration(plan), encoding="utf-8")
    app_file = tmp_path / "to_app.py"
    app_file.write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Dormitory, Region\n"
        "REG = pgd.Registry(Region, Dormitory)\n"
        f"APP = pgdm.MigrationApp(REG, migrations_dir=Path({str(mig_dir)!r}))\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc = await pgdm.run_cli(
            [
                "migration",
                "upgrade",
                "--app",
                "to_app:APP",
                "--dsn",
                pg_db.dsn,
                "--to",
                m2.version,
            ]
        )
        assert rc == 0
        hist = await pgdm.migration_history(pg_db, schema="core")
        assert [r.version for r in hist] == [m1.version, m2.version]
    finally:
        sys.path.remove(str(tmp_path))


async def test_partition_bounds_attach_detach_and_finalize_auto_resume(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    for sch in ("security", "desk", "ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)
    await pg_db.create_all(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        SpeciesType,
        LoyaltyTierType,
        Guest,
        SecurityShift,
        DoorEvent,
        SecurityAlert,
        KeycardIssue,
    )

    # Typed RANGE, LIST, HASH, and DEFAULT partition creation
    b_may = pgd.PartitionBounds.range(
        datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
    )
    sql_may = await pg_db.create_partition(DoorEvent, name="door_event_2026_05", bounds=b_may)
    assert "FOR VALUES FROM" in sql_may

    sql_list = await pg_db.create_partition(
        SecurityAlert, name="security_alert_east", bounds=pgd.PartitionBounds.list("EAST", "NORTH")
    )
    assert "IN ('EAST', 'NORTH')" in sql_list

    sql_hash = await pg_db.create_partition(
        KeycardIssue,
        name="keycard_issue_h0",
        bounds=pgd.PartitionBounds.hash(modulus=2, remainder=0),
    )
    assert "MODULUS 2, REMAINDER 0" in sql_hash

    # Cross-schema and missing-partition mismatches fail closed without false matches
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.detach_partition(Region, "core.no_such_part", concurrently=True)
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.detach_partition(DoorEvent, "core.door_event_2026_05", concurrently=True)
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.detach_partition(DoorEvent, "security.no_such_part", concurrently=True)

    # Concurrent detach (schema-qualified string) -> re-attach -> synchronous detach -> re-attach
    det_sql = await pg_db.detach_partition(
        DoorEvent, "security.door_event_2026_05", concurrently=True
    )
    assert det_sql.endswith("CONCURRENTLY")

    att_sql = await pg_db.attach_partition(DoorEvent, "door_event_2026_05", bounds=b_may)
    assert "ATTACH PARTITION security.door_event_2026_05 FOR VALUES FROM" in att_sql

    det_sync = await pg_db.detach_partition(DoorEvent, "door_event_2026_05", concurrently=False)
    assert det_sync.endswith("security.door_event_2026_05")
    await pg_db.attach_partition(DoorEvent, "door_event_2026_05", bounds=b_may)

    # Causal inhdetachpending FINALIZE auto-resume proof (uses after_connect -> direct mode only)!
    if not pg_info.pgbouncer:

        async def _set_short_timeout(conn: pgt.Connection) -> None:
            await conn.set_config("statement_timeout", "150ms")

        snap_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
        timeout_pool = await pgd.Pool.connect(
            pg_db.dsn, max_size=2, config=pgd.PoolConfig(after_connect=_set_short_timeout)
        )
        try:
            async with snap_pool.transaction(
                pgd.TxOptions(isolation=pgd.enums.IsolationLevel.REPEATABLE_READ)
            ) as tx:
                await tx.all(pgd.select(DoorEvent))
                with pytest.raises(pgd.errors.QueryCanceledError):
                    await timeout_pool.detach_partition(
                        DoorEvent, "door_event_2026_05", concurrently=True
                    )
            # Snapshot TX has committed; inhdetachpending is now true in PostgreSQL!
            resumed_sql = await pg_db.detach_partition(
                DoorEvent, "door_event_2026_05", concurrently=True
            )
            assert resumed_sql.endswith("FINALIZE")
        finally:
            await timeout_pool.close()
            await snap_pool.close()

    # DEFAULT partition creation via PartitionBounds.default() + Table-class detach
    sql_def = await pg_db.create_partition(
        DoorEvent, name="door_event_default", bounds=pgd.PartitionBounds.default()
    )
    assert sql_def.endswith("DEFAULT")
    # PG rejects CONCURRENTLY when a DEFAULT partition exists (55000); synchronous detach succeeds.
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.detach_partition(DoorEvent, DoorEventDefault, concurrently=True)
    det_cls = await pg_db.detach_partition(DoorEvent, DoorEventDefault, concurrently=False)
    assert det_cls.endswith("security.door_event_default")

    with pytest.raises(ValueError, match="cannot combine"):
        await pg_db.detach_partition(
            DoorEvent, "door_event_2026_05", concurrently=True, finalize=True
        )


async def test_declarative_create_partitions_and_rendered_policy_live(
    pg_db: TestDB, tmp_path: Path
) -> None:
    for sch in ("security", "desk", "ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    reg = pgd.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        SpeciesType,
        LoyaltyTierType,
        Guest,
        SecurityShift,
        DoorEvent,
        SecurityAlert,
        KeycardIssue,
    )
    desired = pgdm.snapshot_from_tables(reg, schema="core")
    base_ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="core", tables={}),
        desired,
    )
    part_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreatePartitions(
            table=DoorEvent,
            partitions=(
                (
                    "door_event_2026_05",
                    pgd.PartitionBounds.range(
                        datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
                    ),
                ),
                ("door_event_default", pgd.PartitionBounds.default()),
            ),
        ),
        pgdm.CreatePartitions(
            table=SecurityAlert,
            partitions=(("security_alert_east", pgd.PartitionBounds.list("EAST")),),
        ),
        pgdm.CreatePartitions(
            table=KeycardIssue,
            partitions=(
                ("keycard_issue_h0", pgd.PartitionBounds.hash(modulus=2, remainder=0)),
                ("keycard_issue_h1", pgd.PartitionBounds.hash(modulus=2, remainder=1)),
            ),
        ),
        pgdm.EnableRls(table=Region, force=False),
        pgdm.CreatePolicy(
            table=Region,
            name="region_read_all",
            cmd=pgdm.enums.PolicyCmd.SELECT,
            using=pgd.lit(True),
        ),
    )
    plan = pgdm.compile_plan(
        (*base_ops, *part_ops),
        schema="core",
        version="20261220_000001",
        title="declarative_partitions_and_rls",
    )
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    rendered = pgdm.render_python_migration(plan)
    assert "pgdm.CreatePartitions(" in rendered
    assert "pgdm.CreatePolicy(" in rendered
    (mig_dir / f"{plan.slug}.py").write_text(rendered, encoding="utf-8")

    discovered = pgdm.discover_migrations(mig_dir)
    assert len(discovered) == 1
    recs = await pgdm.upgrade_schema(
        pg_db,
        discovered,
        schema="core",
        schemas=("core", "ops", "desk", "security"),
    )
    assert [r.version for r in recs] == ["20261220_000001"]

    # Live inserts route into declaratively created partitions and RLS policy is present in catalog
    region = await pg_db.insert(Region(code="SAV", name="Savanna"))
    dorm = await pg_db.insert(
        Dormitory(
            region_id=region.region_id,
            code="EH",
            name="East Hall",
            city="Nairobi",
            country="KE",
            timezone="Africa/Nairobi",
            opened_on=date(2026, 1, 1),
        )
    )
    alert = await pg_db.insert(
        SecurityAlert(
            wing="EAST",
            dormitory_id=dorm.dormitory_id,
            message="Trunk detector tripped",
            logged_by="ranger",
            shift_code="DAY",
        )
    )
    assert alert.wing == "EAST"
    live_core = await pgdm.introspect_schema(pg_db, "core")
    assert [p.name for p in live_core.tables["region"].policies] == ["region_read_all"]


async def test_append_only_trigger_enforces_immutability_and_drops_cleanly(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    """SetAppendOnly & append_only=True block UPDATE/DELETE/TRUNCATE and repair trigger drift."""
    from tests.test_support.rbac_fixtures import AppendOnlyAuditEntry

    await pg_db.drop_schema("core", cascade=True)
    reg = pgd.Registry(Region)
    base_ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="core", tables={}),
        pgdm.snapshot_from_tables(reg, schema="core"),
    )
    enable_ao = pgdm.SetAppendOnly(table=Region, enabled=True)
    plan_v1 = pgdm.compile_plan(
        (*base_ops, enable_ao),
        schema="core",
        version="20261221_000001",
        title="region_append_only",
    )
    mig_dir = tmp_path / "append_only_migs"
    mig_dir.mkdir()
    src_v1 = pgdm.render_python_migration(plan_v1)
    assert "pgdm.SetAppendOnly(" in src_v1
    (mig_dir / f"{plan_v1.slug}.py").write_text(src_v1, encoding="utf-8")

    disable_ao = pgdm.SetAppendOnly(table=Region, enabled=False)
    plan_v2 = pgdm.compile_plan(
        (disable_ao,),
        schema="core",
        version="20261221_000002",
        title="drop_region_append_only",
    )
    src_v2 = pgdm.render_python_migration(plan_v2)
    assert "pgdm.SetAppendOnly(" in src_v2
    (mig_dir / f"{plan_v2.slug}.py").write_text(src_v2, encoding="utf-8")

    m1, m2 = pgdm.discover_migrations(mig_dir)
    await pgdm.upgrade_schema(pg_db, (m1,), schema="core", tables=reg)

    # INSERT succeeds; UPDATE, DELETE, and TRUNCATE fail with ERRCODE 55000
    inserted = await pg_db.insert(Region(code="IMM", name="Immutable"))
    with pytest.raises(pgd.errors.PostgresError, match="append-only") as upd_exc:
        await pg_db.execute(
            pgd.update(Region).where(Region.region_id == inserted.region_id).set(name="Tampered")
        )
    assert upd_exc.value.sqlstate == "55000"

    with pytest.raises(pgd.errors.PostgresError, match="append-only") as del_exc:
        await pg_db.execute(pgd.delete(Region).where(Region.region_id == inserted.region_id))
    assert del_exc.value.sqlstate == "55000"

    # Disabling append_only requires allow_breaking=True, then UPDATE & DELETE succeed
    with pytest.raises(pgdm.UnsafeMigrationError):
        await pgdm.upgrade_schema(pg_db, (m1, m2), schema="core", tables=reg)

    await pgdm.upgrade_schema(
        pg_db,
        (m1, m2),
        schema="core",
        tables=reg,
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    updated_count = await pg_db.execute(
        pgd.update(Region).where(Region.region_id == inserted.region_id).set(name="Mutable")
    )
    assert updated_count == 1
    deleted_count = await pg_db.execute(
        pgd.delete(Region).where(Region.region_id == inserted.region_id)
    )
    assert deleted_count == 1

    # Model-driven append_only=True end-to-end: sync, TRUNCATE block, and tamper/disable drift.
    await pg_db.drop_schema("workspace", cascade=True)
    ao_reg = pgd.Registry(AppendOnlyAuditEntry)
    await pgdm.sync_schema(pg_db, ao_reg, schema="workspace", title="init_append_only_model")
    assert (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync
    await pg_db.insert(AppendOnlyAuditEntry(event_code="ev_1", payload="sealed"))

    import importlib

    q_int = importlib.import_module("pgdorm.query._internal")
    cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")

    async def _raw_ddl(sql: str) -> None:
        await cw.execute_standalone_ddl(pg_db._engine, q_int.CompiledDdl(sql=sql))

    # TRUNCATE is blocked at database level with ERRCODE 55000.
    with pytest.raises(pgd.errors.PostgresError, match="append-only") as trunc_exc:
        await _raw_ddl("TRUNCATE workspace.append_only_audit_entry")
    assert trunc_exc.value.sqlstate == "55000"

    # Tampering #1: DISABLE TRIGGER ALL -> drift detected -> sync repairs.
    await _raw_ddl("ALTER TABLE workspace.append_only_audit_entry DISABLE TRIGGER ALL")
    drift_dis = await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)
    assert not drift_dis.in_sync
    repair_plan = await pgdm.plan_migration(pg_db, ao_reg, schema="workspace")
    assert repair_plan.ops == (pgdm.SetAppendOnly(table="append_only_audit_entry", enabled=True),)
    await pgdm.sync_schema(
        pg_db,
        ao_reg,
        schema="workspace",
        title="repair_disabled_triggers",
        policy=pgdm.MigrationPolicy(allow_drift=True),
    )
    assert (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync

    # Tampering #2: DROP TRIGGER -> drift detected -> sync repairs.
    await _raw_ddl(
        "DROP TRIGGER trg__append_only_truncate__append_only_audit_entry "
        "ON workspace.append_only_audit_entry"
    )
    assert not (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync
    await pgdm.sync_schema(
        pg_db,
        ao_reg,
        schema="workspace",
        title="repair_dropped_trigger",
        policy=pgdm.MigrationPolicy(allow_drift=True),
    )
    assert (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync

    # Tampering #3: altered function body -> drift detected -> sync repairs.
    await _raw_ddl(
        "CREATE OR REPLACE FUNCTION workspace._pgdorm_forbid_mutation() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$"
    )
    assert not (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync
    await pgdm.sync_schema(
        pg_db,
        ao_reg,
        schema="workspace",
        title="repair_tampered_function",
        policy=pgdm.MigrationPolicy(allow_drift=True),
    )
    assert (await pgdm.check_drift(pg_db, schema="workspace", tables=ao_reg)).in_sync
