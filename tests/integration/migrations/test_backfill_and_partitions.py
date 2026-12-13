"""Live PG 19 tests for RunPython(atomic=False), backfill_batches, roundtrip, and partitions."""

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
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
    reg = pg.Registry(Region)
    desired = pgm.snapshot_from_tables(reg, schema="core")
    init_ops = pgm.diff_snapshots(pgm.SchemaSnapshot(schema="core", tables={}), desired)
    m1 = pgm.Migration(version="20260601_000001", title="init_region", ops=init_ops)
    await pgm.upgrade_schema(pg_db, (m1,), schema="core", tables=reg)

    await pg_db.execute(
        pg.insert_many(
            Region,
            [{"code": f"R{i:02d}", "name": "PENDING"} for i in range(1, 8)],
            by_name=True,
        )
    )

    # Validation guards on backfill_batches
    with pytest.raises(ValueError, match="batch_size must be >= 1"):
        await pgm.backfill_batches(
            pg_db, Region, where=Region.name == "PENDING", set={Region.name: "DONE"}, batch_size=0
        )
    with pytest.raises(ValueError, match="max_batches must be >= 1"):
        await pgm.backfill_batches(
            pg_db, Region, where=Region.name == "PENDING", set={Region.name: "DONE"}, max_batches=0
        )
    with pytest.raises(pgm.MigrationError, match="non-empty"):
        await pgm.backfill_batches(pg_db, Region, where=Region.name == "PENDING", set={})
    with pytest.raises(pgm.MigrationError, match="Unknown column"):
        await pgm.backfill_batches(
            pg_db, Region, where=Region.name == "PENDING", set={"no_such_col": "x"}
        )
    with pytest.raises(pgm.MigrationError, match="single-column primary key"):
        await pgm.backfill_batches(
            pg_db,
            SecurityAlert,
            where=SecurityAlert.message == "x",
            set={SecurityAlert.message: "y"},
        )

    # Deterministic partial backfill via max_batches=1, then resume via RunPython(atomic=False)
    partial = await pgm.backfill_batches(
        pg_db,
        Region,
        where=Region.name == "PENDING",
        set={Region.name: "BACKFILLED"},
        batch_size=2,
        max_batches=1,
    )
    assert partial == 2

    observed_leases: list[datetime] = []

    async def _finish_backfill(pool: pg.Pool) -> None:
        assert isinstance(pool, pg.Pool)
        before_row = await pool.one(
            pg.select(pgm.MigrationRecord)
            .columns(pgm.MigrationRecord.lease_expires_at)
            .where(pgm.MigrationRecord.migration_status_type_id == pgm.MigrationStatus.RUNNING)
        )
        assert isinstance(before_row[0], datetime)
        observed_leases.append(before_row[0])
        await asyncio.sleep(0.02)
        updated = await pgm.backfill_batches(
            pool,
            Region,
            where=Region.name == "PENDING",
            set={"name": "BACKFILLED"},
            batch_size=2,
        )
        assert updated == 5
        after_row = await pool.one(
            pg.select(pgm.MigrationRecord)
            .columns(pgm.MigrationRecord.lease_expires_at)
            .where(pgm.MigrationRecord.migration_status_type_id == pgm.MigrationStatus.RUNNING)
        )
        assert isinstance(after_row[0], datetime)
        observed_leases.append(after_row[0])

    non_tx_op = pgm.RunPython(name="finish_region_backfill", fn=_finish_backfill, atomic=False)
    # Non-atomic RunPython inside a Transaction must fail closed
    non_tx_step = pgm.compile_plan((non_tx_op,), schema="core").steps[0]
    async with pg_db.transaction() as tx:
        with pytest.raises(pgm.MigrationError, match="requires a Pool"):
            await pgm.execute_step(tx, non_tx_step)

    m2 = pgm.Migration(version="20260601_000002", title="backfill_regions", ops=(non_tx_op,))
    await pgm.upgrade_schema(pg_db, (m1, m2), schema="core", tables=reg)
    assert len(observed_leases) == 2
    assert observed_leases[1] > observed_leases[0]

    # Idempotent re-run updates 0 rows
    again = await pgm.backfill_batches(
        pg_db, Region, where=Region.name == "PENDING", set={Region.name: "BACKFILLED"}, batch_size=2
    )
    assert again == 0
    remaining = await pg_db.all(pg.select(Region).where(Region.name != "BACKFILLED"))
    assert remaining == []


async def test_backfill_batches_retries_55p03_without_skipping_rows(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_all(Region)
    inserted = await pg_db.all(
        pg.insert_many(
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
            await tx.one(pg.select(Region).where(Region.region_id == target_pk).for_update())
            lock_acquired.set()
            await asyncio.sleep(0.12)

    blocker = asyncio.create_task(_hold_row_lock())
    await lock_acquired.wait()
    updated = await pgm.backfill_batches(
        pg_db,
        Region,
        where=Region.name == "TODO",
        set={Region.name: "LOCK_SAFE"},
        batch_size=3,
        lock_timeout="40ms",
    )
    await blocker
    # Zero skipped rows: all 6 rows updated after retry!
    assert updated == 6
    rows = await pg_db.all(pg.select(Region).where(Region.name == "LOCK_SAFE"))
    assert len(rows) == 6

    # Exhausting 55P03 retries raises LockNotAvailableError
    await pg_db.execute(
        pg.update(Region).set(name="STILL_LOCKED").where(Region.name == "LOCK_SAFE")
    )
    lock2 = asyncio.Event()
    release2 = asyncio.Event()

    async def _hold_long_lock() -> None:
        async with pg_db.transaction() as tx:
            await tx.one(pg.select(Region).where(Region.region_id == target_pk).for_update())
            lock2.set()
            await release2.wait()

    blocker2 = asyncio.create_task(_hold_long_lock())
    await lock2.wait()
    try:
        with pytest.raises(pg.LockNotAvailableError):
            await pgm.backfill_batches(
                pg_db,
                Region,
                where=Region.name == "STILL_LOCKED",
                set={Region.name: "NEVER"},
                batch_size=3,
                lock_timeout="15ms",
            )
    finally:
        release2.set()
        await blocker2


async def test_backfill_enum_fk_reuses_batched_engine(pg_db: TestDB) -> None:
    from tests.test_support.dorm import Species

    await pg_db.drop_schema("desk", cascade=True)
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_all(SpeciesType, LoyaltyTierType, RoomCategoryType, Guest)

    # Add a nullable FK column on desk.guest pointing to core.room_category_type and backfill
    m_prep = pgm.Migration(
        version="20260602_000001",
        title="add_legacy_fk_col",
        ops=(
            pgm.AddColumn(
                table="desk.guest",
                column=pgm.ColumnSnapshot(
                    name="room_category_type_id", pg_type="integer", nullable=True
                ),
            ),
        ),
    )
    policy = pgm.MigrationPolicy(schemas=("core", "desk"))
    await pgm.upgrade_schema(pg_db, (m_prep,), schema="desk", policy=policy)
    inserted = await pg_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email=f"bf-{i}@savanna.org",
                    first_name="Guest",
                    last_name=f"N{i}",
                    species_type_id=Species.SAVANNA,
                    country="KE",
                    phone=phone,
                )
                for i, phone in enumerate(
                    (None, None, None, None, None, "penthouse"),
                    start=1,
                )
            ],
        ).returning(Guest.guest_id)
    )
    guest_ids = [row[0] for row in inserted]
    bf_op = pgm.op_from_dict(
        {
            "op": "backfill_enum_fk",
            "table": "desk.guest",
            "fk_col": "room_category_type_id",
            "old_col": "phone",
            "type_schema": "core",
            "type_table": "room_category_type",
            "type_pk": "room_category_type_id",
            "batch_size": 2,
        }
    )
    bf_step = pgm.compile_plan((bf_op,), schema="desk").steps[0]
    async with pg_db.transaction() as tx:
        with pytest.raises(pgm.MigrationError, match="requires a Pool"):
            await pgm.execute_step(tx, bf_step)

    # First pass populates row 6 ("penthouse"), leaving rows 1..5 NULL for the multi-batch pass.
    m_bf1 = pgm.Migration(
        version="20260602_000002", title="batched_enum_backfill_seed", ops=(bf_op,)
    )
    await pgm.upgrade_schema(pg_db, (m_prep, m_bf1), schema="desk", policy=policy)

    # Populate rows 1..4 with matching + unmapped codes; row 5 stays NULL, row 6 is already filled.
    for gid, code in zip(guest_ids[:4], ("bunk", "bunk", "pod", "unmapped"), strict=True):
        await pg_db.execute(pg.update(Guest).set(phone=code).where(Guest.guest_id == gid))

    m_bf2 = pgm.Migration(version="20260602_000003", title="batched_enum_backfill", ops=(bf_op,))
    await pgm.upgrade_schema(pg_db, (m_prep, m_bf1, m_bf2), schema="desk", policy=policy)
    await pg_db.drop_schema("desk", cascade=True)
    await pg_db.drop_schema("core", cascade=True)


async def test_upgrade_to_version_cli_and_assert_migration_roundtrip(
    pg_db: TestDB, tmp_path: Path
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    reg = pg.Registry(Region, Dormitory)
    s_empty = pgm.SchemaSnapshot(schema="core", tables={})
    s_m1 = pgm.snapshot_from_tables(Region, schema="core")
    s_m2 = pgm.snapshot_from_tables(reg, schema="core")

    m1 = pgm.Migration(
        version="20260603_000001",
        title="create_region",
        ops=pgm.diff_snapshots(s_empty, s_m1),
    )
    m2 = pgm.Migration(
        version="20260603_000002",
        title="create_dormitory",
        ops=pgm.diff_snapshots(s_m1, s_m2),
    )
    m3 = pgm.Migration(
        version="20260603_000003",
        title="analyze_dormitory",
        ops=(pgm.AnalyzeTable(table="core.dormitory"),),
    )

    with pytest.raises(pgm.MigrationError, match="Unknown target migration version"):
        await pgm.upgrade_schema(
            pg_db, (m1, m2, m3), schema="core", tables=reg, to="20990101_000001"
        )

    # Upgrade only through m1 (`to=m1.version`)
    applied_1 = await pgm.upgrade_schema(
        pg_db, (m1, m2, m3), schema="core", tables=reg, to=m1.version
    )
    assert [r.version for r in applied_1] == [m1.version]

    # CLI `migration upgrade --to m2.version` applies only m2
    mig_dir = tmp_path / "to_migs"
    mig_dir.mkdir()
    for m in (m1, m2, m3):
        plan = pgm.compile_plan(m.ops, schema="core", version=m.version, title=m.title)
        (mig_dir / f"{m.slug}.py").write_text(pgm.render_python_migration(plan), encoding="utf-8")
    app_file = tmp_path / "to_app.py"
    app_file.write_text(
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n"
        "from tests.test_support.dorm import Dormitory, Region\n"
        "REG = pg.Registry(Region, Dormitory)\n"
        f"APP = pgm.MigrationApp(REG, migrations_dir={str(mig_dir)!r})\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc = await pgm.run_cli(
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
        hist = await pgm.migration_history(pg_db, schema="core")
        assert [r.version for r in hist] == [m1.version, m2.version]
    finally:
        sys.path.remove(str(tmp_path))

    # Full assert_migration_roundtrip on a fresh schema + fresh ledger, then idempotent re-run
    await pg_db.drop_schema("_pgdorm", cascade=True)
    await pg_db.drop_schema("core", cascade=True)
    app = pgm.MigrationApp(reg, migrations=(m1, m2, m3))
    await pgm.assert_migration_roundtrip(pg_db, app)
    await pgm.assert_migration_roundtrip(pg_db, app)

    # Also test assert_migration_roundtrip detects unmigrated tables (non-empty plan)
    incomplete_app = pgm.MigrationApp(
        pg.Registry(Region, Dormitory, RoomCategoryType),
        migrations=(m1, m2, m3),
    )
    with pytest.raises(AssertionError, match="Expected empty plan"):
        await pgm.assert_migration_roundtrip(pg_db, incomplete_app)

    # And detects out-of-band drift at head
    await pg_db.create_all(RoomCategoryType)
    with pytest.raises(AssertionError, match="Expected clean drift"):
        await pgm.assert_migration_roundtrip(pg_db, app)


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
    b_may = pgm.PartitionBounds.range(
        datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
    )
    sql_may = await pg_db.create_partition(DoorEvent, name="door_event_2026_05", bounds=b_may)
    assert "FOR VALUES FROM" in sql_may

    sql_list = await pg_db.create_partition(
        SecurityAlert, name="security_alert_east", bounds=pgm.PartitionBounds.list("EAST", "NORTH")
    )
    assert "IN ('EAST', 'NORTH')" in sql_list

    sql_hash = await pg_db.create_partition(
        KeycardIssue,
        name="keycard_issue_h0",
        bounds=pgm.PartitionBounds.hash(modulus=2, remainder=0),
    )
    assert "MODULUS 2, REMAINDER 0" in sql_hash

    # Cross-schema and missing-partition mismatches fail closed without false matches
    with pytest.raises(pg.PostgresError):
        await pg_db.detach_partition(Region, "core.no_such_part", concurrently=True)
    with pytest.raises(pg.PostgresError):
        await pg_db.detach_partition(DoorEvent, "core.door_event_2026_05", concurrently=True)
    with pytest.raises(pg.PostgresError):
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

        snap_pool = await pg.Pool.connect(pg_db.dsn, max_size=2)
        timeout_pool = await pg.Pool.connect(
            pg_db.dsn, max_size=2, after_connect=_set_short_timeout
        )
        try:
            async with snap_pool.transaction(
                isolation=pg.enums.IsolationLevel.REPEATABLE_READ
            ) as tx:
                await tx.all(pg.select(DoorEvent))
                with pytest.raises(pg.QueryCanceledError):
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
        DoorEvent, name="door_event_default", bounds=pgm.PartitionBounds.default()
    )
    assert sql_def.endswith("DEFAULT")
    # PG rejects CONCURRENTLY when a DEFAULT partition exists (55000); synchronous detach succeeds.
    with pytest.raises(pg.PostgresError):
        await pg_db.detach_partition(DoorEvent, DoorEventDefault, concurrently=True)
    det_cls = await pg_db.detach_partition(DoorEvent, DoorEventDefault, concurrently=False)
    assert det_cls.endswith("security.door_event_default")

    with pytest.raises(ValueError, match="cannot combine"):
        await pg_db.detach_partition(
            DoorEvent, "door_event_2026_05", concurrently=True, finalize=True
        )
