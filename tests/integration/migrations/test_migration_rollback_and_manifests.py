"""Live PG 19 integration tests for tamper-sealed JSON manifests and ledger-backed rollbacks."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm._pgdorm import ForeignKeyViolationError
from pgdorm.migrate._catalog import MigrationModeEnum
from pgdorm.migrate._exec._ledger import acquire_running, begin_rollback, complete_rollback
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType


def _local_dorm_snapshots() -> tuple[pgm.TableSnapshot, pgm.TableSnapshot, pgm.TableSnapshot]:
    """Extract Dormitory TableSnapshots unbound to a fixed schema so each test stays isolated."""
    snap = pgm.snapshot_from_tables(Region, Dormitory, RoomCategoryType, schema="core")
    region_raw = snap.tables["region"]
    region = replace(
        region_raw,
        schema=None,
        foreign_keys=tuple(replace(fk, ref_schema=None) for fk in region_raw.foreign_keys),
    )
    dorm_raw = snap.tables["dormitory"]
    dorm = replace(
        dorm_raw,
        schema=None,
        foreign_keys=tuple(replace(fk, ref_schema=None) for fk in dorm_raw.foreign_keys),
    )
    room_cat = replace(snap.tables["room_category_type"], schema=None)
    return region, dorm, room_cat


async def test_json_manifest_upgrade_atomic_rollback_and_reapply(
    pg_db: TestDB, tmp_path: Path
) -> None:
    region, dorm, _ = _local_dorm_snapshots()
    empty = await pgm.introspect_schema(pg_db, pg_db.schema)

    # 1. Build 2 tamper-sealed JSON migrations via render_migration_json and discover from Path
    op1 = pgm.CreateTable(table=region)
    s1 = pgm.apply_ops(empty, (op1,))
    p1 = pgm.compile_plan(
        (op1,),
        schema=pg_db.schema,
        version="20261210_000001",
        title="create_region",
        current_snapshot=empty,
        target_snapshot=s1,
    )
    op2 = pgm.CreateTable(table=dorm)
    s2 = pgm.apply_ops(s1, (op2,))
    p2 = pgm.compile_plan(
        (op2,),
        schema=pg_db.schema,
        version="20261210_000002",
        title="create_dormitory",
        current_snapshot=s1,
        target_snapshot=s2,
    )
    migs_dir = tmp_path / "migs"
    migs_dir.mkdir()
    (migs_dir / f"{p1.slug}.json").write_text(pgm.render_migration_json(p1), encoding="utf-8")
    (migs_dir / f"{p2.slug}.json").write_text(pgm.render_migration_json(p2), encoding="utf-8")

    discovered = pgm.discover_migrations(migs_dir)
    assert [m.version for m in discovered] == ["20261210_000001", "20261210_000002"]

    # 2. Upgrade both migrations and verify snapshots + hashes persisted
    applied = await pgm.upgrade_schema(pg_db, discovered, schema=pg_db.schema)
    assert len(applied) == 2
    assert applied[0].before_snapshot_hash == empty.canonical_hash()
    assert applied[1].before_snapshot_hash == applied[0].after_snapshot_hash

    # 3. Pre-flight hazard gate blocks destructive DROP TABLE unless allow_destructive=True
    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema)

    # 4. Single-tx atomic rollback of M2 (DDL + hash check + ROLLED_BACK + ROLLBACK event in 1 tx)
    rolled = await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema, allow_destructive=True)
    assert len(rolled) == 1
    assert rolled[0].version == "20261210_000002"
    assert rolled[0].migration_status_type_id is pgm.MigrationStatus.ROLLED_BACK

    live_after = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert set(live_after.tables) == {"region"}
    assert live_after.canonical_hash() == applied[0].after_snapshot_hash

    # Verify ROLLBACK event logged and chronological migration_steps() order (forward -> rollback)
    events = await pgm.migration_events(pg_db, migration_id=rolled[0].migration_id)
    assert any(e.migration_event_type_id.name == "ROLLBACK" for e in events)
    steps = await pgm.migration_steps(pg_db, migration_id=rolled[0].migration_id)
    assert len(steps) >= 2
    assert steps[0].op_kind == "create_table"
    assert steps[-1].op_kind == "drop_table"
    assert [s.migration_step_id for s in steps] == sorted(s.migration_step_id for s in steps)

    # 5. Re-applying M2 succeeds cleanly because partial unique index is scoped to APPLIED
    reapplied = await pgm.upgrade_schema(pg_db, discovered, schema=pg_db.schema)
    assert [r.version for r in reapplied] == ["20261210_000002"]
    assert reapplied[0].migration_status_type_id is pgm.MigrationStatus.APPLIED
    hist = await pgm.migration_history(pg_db, schema=pg_db.schema)
    assert [r.migration_status_type_id for r in hist] == [
        pgm.MigrationStatus.APPLIED,
        pgm.MigrationStatus.ROLLED_BACK,
        pgm.MigrationStatus.APPLIED,
    ]

    # 6. Multi-step rollback via --to and rolling back all (including root) via steps=2
    assert (
        await pgm.rollback_schema(
            pg_db, to="20261210_000002", schema=pg_db.schema, allow_destructive=True
        )
        == []
    )
    rolled_to = await pgm.rollback_schema(
        pg_db, to="20261210_000001", schema=pg_db.schema, allow_destructive=True
    )
    assert [r.version for r in rolled_to] == ["20261210_000002"]
    rolled_root = await pgm.rollback_schema(
        pg_db, steps=1, schema=pg_db.schema, allow_destructive=True
    )
    assert [r.version for r in rolled_root] == ["20261210_000001"]
    assert (await pgm.introspect_schema(pg_db, pg_db.schema)).tables == frozendict()
    # Rolling back when nothing is applied is a clean no-op
    assert await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema) == []


async def test_rollback_validation_baseline_runpython_rls_and_drift_abort(
    pg_db: TestDB,
) -> None:
    region, _, _ = _local_dorm_snapshots()

    # Validate steps / to error cases
    with pytest.raises(ValueError, match="at most one"):
        await pgm.plan_rollback(pg_db, steps=1, to="20261210_000001", schema=pg_db.schema)
    with pytest.raises(ValueError, match=">= 1"):
        await pgm.plan_rollback(pg_db, steps=0, schema=pg_db.schema)

    # Create region and baseline, then apply M1 (add_col) + M2 (RunPython) + M3 (RLS/Policy/Grant)
    await pgm.apply_ddl(pg_db, pgm.CreateTable(table=region), schema=pg_db.schema)
    base_rec = await pgm.baseline_schema(pg_db, schema=pg_db.schema, title="base_region")

    # Use RunPython with reversible DDL via apply_ddl on tx (100% typed, zero raw SQL!)
    marker_col = pgm.ColumnSnapshot(name="py_marker", pg_type="text", nullable=True)

    async def fwd_py(tx: pg.Transaction) -> None:
        await pgm.apply_ddl(
            tx, pgm.AddColumn(table="region", column=marker_col), schema=pg_db.schema
        )

    async def rev_py(tx: pg.Transaction) -> None:
        await pgm.apply_ddl(
            tx, pgm.DropColumn(table="region", column="py_marker"), schema=pg_db.schema
        )

    m1 = pgm.Migration(
        version="20990101_000001",
        title="add_tagline",
        ops=(
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="tagline", pg_type="text", nullable=True),
            ),
        ),
    )
    m2 = pgm.Migration(
        version="20990101_000002",
        title="py_marker",
        ops=(pgm.RunPython(name="py_marker", fn=fwd_py, reverse_fn=rev_py),),
    )
    m3 = pgm.Migration(
        version="20990101_000003",
        title="enable_rls_and_grant",
        ops=(
            pgm.EnableRls(table="region", force=True),
            pgm.CreatePolicy(table="region", name="p_region_all", using_sql="true"),
            pgm.GrantSchema(schema=pg_db.schema, role="pg_read_all_data"),
        ),
    )
    m4_unapplied = pgm.Migration(version="20990101_000004", title="future_mig", ops=())

    await pgm.upgrade_schema(pg_db, (m1, m2, m3), schema=pg_db.schema)

    # VersionTooNew diagnostic vs unknown version vs steps > applied
    with pytest.raises(pgm.HistoryDivergenceError, match="not applied yet"):
        await pgm.plan_rollback(
            pg_db,
            to=m4_unapplied.version,
            schema=pg_db.schema,
            migrations=(m1, m2, m3, m4_unapplied),
        )
    with pytest.raises(pgm.HistoryDivergenceError, match="not in applied migrations"):
        await pgm.plan_rollback(pg_db, to="20990101_999999", schema=pg_db.schema)
    with pytest.raises(pgm.HistoryDivergenceError, match="only 4 applied"):
        await pgm.plan_rollback(pg_db, steps=5, schema=pg_db.schema)

    # Rolling back BASELINE itself is rejected; stopping --to baseline works cleanly
    with pytest.raises(pgm.IrreversibleMigrationError, match="BASELINE"):
        await pgm.plan_rollback(pg_db, steps=4, schema=pg_db.schema, migrations=(m1, m2, m3))

    # M3 (RLS + Policy + Grant): verify live rollback works cleanly
    rb3 = await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema, allow_breaking=True)
    assert [r.version for r in rb3] == [m3.version]
    snap_after_rb3 = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert snap_after_rb3.tables["region"].rls_enabled is False
    assert snap_after_rb3.tables["region"].policies == ()

    # M2 (RunPython): missing migrations= raises IrreversibleMigrationError; bad checksum raises
    with pytest.raises(pgm.IrreversibleMigrationError, match="pass `migrations=`"):
        await pgm.plan_rollback(pg_db, steps=1, schema=pg_db.schema)
    tampered_m2 = replace(
        m2, ops=(pgm.RunPython(name="different_name", fn=fwd_py, reverse_fn=rev_py),)
    )
    with pytest.raises(pgm.ChecksumMismatchError, match="Checksum mismatch"):
        await pgm.plan_rollback(pg_db, steps=1, schema=pg_db.schema, migrations=(tampered_m2,))
    rb2 = await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema, migrations=(m1, m2, m3))
    assert [r.version for r in rb2] == [m2.version]
    assert (
        "py_marker"
        not in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables["region"].column_map()
    )

    # Drift abort: mutate schema out-of-band before rolling back M1 -> DriftError aborts atomically
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="region",
            column=pgm.ColumnSnapshot(name="rogue_col", pg_type="text", nullable=True),
        ),
        schema=pg_db.schema,
    )
    with pytest.raises(pgm.DriftError):
        await pgm.rollback_schema(pg_db, steps=1, schema=pg_db.schema, allow_destructive=True)
    # DDL was rolled back inside PG (tagline still present!) and status restored to APPLIED!
    snap_still = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "tagline" in snap_still.tables["region"].column_map()
    hist_after_abort = await pgm.migration_history(pg_db, schema=pg_db.schema)
    m1_rec = next(r for r in hist_after_abort if r.version == m1.version)
    assert m1_rec.migration_status_type_id is pgm.MigrationStatus.APPLIED

    # Remove rogue column -> rollback --to baseline with verify_snapshot=False succeeds cleanly!
    await pgm.apply_ddl(
        pg_db, pgm.DropColumn(table="region", column="rogue_col"), schema=pg_db.schema
    )
    rb1 = await pgm.rollback_schema(
        pg_db,
        to=base_rec.version,
        schema=pg_db.schema,
        allow_destructive=True,
        options=pgm.RollbackOptions(verify_snapshot=False),
    )
    assert [r.version for r in rb1] == [m1.version]


async def test_nontx_concurrent_index_rollback_dirty_guard_and_locks(pg_db: TestDB) -> None:
    region, _, _ = _local_dorm_snapshots()
    idx = pgm.IndexSnapshot(name="uq_region_name_rb", columns=("name",), unique=True)
    m1 = pgm.Migration(
        version="20261210_100001",
        title="create_region_and_idx",
        ops=(
            pgm.CreateTable(table=region),
            pgm.CreateIndex(table="region", index=idx),
        ),
    )
    m2 = pgm.Migration(
        version="20261210_100002",
        title="drop_idx",
        ops=(pgm.DropIndex(table="region", name="uq_region_name_rb"),),
    )
    # 1. Non-tx rollback (DropIndex + AddColumn -> tx DropColumn + non-tx CREATE INDEX CONCURRENTLY)
    m2_multi = pgm.Migration(
        version="20261210_100002",
        title="drop_idx_and_add_col",
        ops=(
            pgm.DropIndex(table="region", name="uq_region_name_rb"),
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="extra_note", pg_type="text", nullable=True),
            ),
        ),
    )
    applied = await pgm.upgrade_schema(pg_db, (m1, m2_multi), schema=pg_db.schema)
    assert len(applied) == 2

    # Multi-group rollback (tx group DropColumn + non-tx group CREATE UNIQUE INDEX CONCURRENTLY)
    rb_ok = await pgm.rollback_schema(
        pg_db,
        steps=1,
        schema=pg_db.schema,
        allow_destructive=True,
        options=pgm.RollbackOptions(online=True),
    )
    assert [r.version for r in rb_ok] == [m2_multi.version]
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert any(i.name == "uq_region_name_rb" for i in snap.tables["region"].indexes)
    assert "extra_note" not in snap.tables["region"].column_map()

    # Zero-step rollback (AnalyzeTable -> empty reverse ops) with verify_snapshot=False
    m_noop = pgm.Migration(
        version="20261210_100003",
        title="analyze_only",
        ops=(pgm.AnalyzeTable(table="region"),),
    )
    await pgm.upgrade_schema(pg_db, (m1, m_noop), schema=pg_db.schema)
    rb_noop = await pgm.rollback_schema(
        pg_db,
        steps=1,
        schema=pg_db.schema,
        options=pgm.RollbackOptions(verify_snapshot=False),
    )
    assert [r.version for r in rb_noop] == [m_noop.version]

    # Multi-group abort before commit: dependent view blocks tx-group 0 -> abort_rollback restores
    applied_m2 = await pgm.upgrade_schema(pg_db, (m1, m2_multi), schema=pg_db.schema)
    assert len(applied_m2) == 1
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateOrReplaceView(
            schema=pg_db.schema,
            name="v_dep_extra",
            definition=f'SELECT extra_note FROM "{pg_db.schema}".region',
        ),
        schema=pg_db.schema,
    )
    with pytest.raises(pg.PostgresError):
        await pgm.rollback_schema(
            pg_db,
            steps=1,
            schema=pg_db.schema,
            allow_destructive=True,
            options=pgm.RollbackOptions(online=True),
        )
    # Failed in group 0 (tx, committed_groups == 0, not started_non_tx) -> cleanly restored APPLIED
    hist_mid = await pgm.migration_history(pg_db, schema=pg_db.schema)
    rec_mid = next(r for r in hist_mid if r.migration_id == applied_m2[0].migration_id)
    assert rec_mid.migration_status_type_id is pgm.MigrationStatus.APPLIED
    # Drop blocking view so m2_multi rolls back cleanly, then test non-tx failure -> dirty FAILED!
    await pgm.apply_ddl(
        pg_db,
        pgm.DropView(schema=pg_db.schema, name="v_dep_extra"),
        schema=pg_db.schema,
    )
    await pgm.rollback_schema(
        pg_db,
        steps=1,
        schema=pg_db.schema,
        allow_destructive=True,
        options=pgm.RollbackOptions(online=True),
    )

    # Clean transactional forward failure does NOT mark schema dirty (PG rolled back 100% of DDL)
    m_clean_fail = pgm.Migration(
        version="20261210_100004",
        title="clean_tx_fail",
        ops=(
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(name="chk_missing_col", expr_sql="no_such_col > 0"),
            ),
        ),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, (m1, m_clean_fail), schema=pg_db.schema)
    # plan_rollback still succeeds cleanly because clean_tx_fail had 0 APPLIED / 0 non-tx steps
    assert len(await pgm.plan_rollback(pg_db, steps=1, schema=pg_db.schema)) == 1

    # 2. Pure non-tx failure: DropIndex -> CREATE UNIQUE INDEX CONCURRENTLY fails on missing column!
    applied2 = await pgm.upgrade_schema(pg_db, (m1, m2), schema=pg_db.schema)
    assert len(applied2) == 1
    await pgm.apply_ddl(pg_db, pgm.DropColumn(table="region", column="name"), schema=pg_db.schema)
    # P0 #2: Because a non-tx step started, row MUST be marked FAILED (dirty), NOT restored APPLIED!
    with pytest.raises(pg.PostgresError):
        await pgm.rollback_schema(
            pg_db,
            steps=1,
            schema=pg_db.schema,
            options=pgm.RollbackOptions(online=True),
        )
    hist = await pgm.migration_history(pg_db, schema=pg_db.schema)
    failed_m2 = next(r for r in hist if r.migration_id == applied2[0].migration_id)
    assert failed_m2.migration_status_type_id is pgm.MigrationStatus.FAILED

    # Dirty guard blocks BOTH plan_rollback AND upgrade_schema with clear HistoryDivergenceError
    with pytest.raises(pgm.HistoryDivergenceError, match="Dirty failed migration"):
        await pgm.plan_rollback(pg_db, steps=1, schema=pg_db.schema)
    with pytest.raises(pgm.HistoryDivergenceError, match="Dirty failed migration"):
        await pgm.upgrade_schema(pg_db, (m1, m2), schema=pg_db.schema)

    # Partial forward failure (step 0 tx APPLIED, step 1 non-tx FAILED) blocks plan_rollback!
    partial_sch = f"{pg_db.schema}_partial_fwd"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=partial_sch, if_not_exists=True))
    try:
        m_part_init = pgm.Migration(
            version="20261210_200001", title="init_part", ops=(pgm.CreateTable(table=region),)
        )
        m_part_fail = pgm.Migration(
            version="20261210_200002",
            title="partial_fwd_fail",
            ops=(
                pgm.AddColumn(
                    table="region",
                    column=pgm.ColumnSnapshot(name="part_col", pg_type="text", nullable=True),
                ),
                pgm.CreateIndex(
                    table="region",
                    index=pgm.IndexSnapshot(name="idx_bad_col", columns=("no_such_col",)),
                ),
            ),
        )
        await pgm.upgrade_schema(pg_db, (m_part_init,), schema=partial_sch)
        with pytest.raises(pg.PostgresError):
            await pgm.upgrade_schema(pg_db, (m_part_init, m_part_fail), schema=partial_sch)
        with pytest.raises(pgm.HistoryDivergenceError, match="Dirty failed migration"):
            await pgm.plan_rollback(pg_db, steps=1, schema=partial_sch)
    finally:
        await pgm.apply_ddl(pg_db, pgm.DropSchema(schema=partial_sch, if_exists=True, cascade=True))

    # 3. Lock contention & SQL branch coverage checks on ledger rollback primitives
    with pytest.raises(pgm.MigrationLockError, match="no longer in APPLIED state"):
        await begin_rollback(pg_db, target_schema=pg_db.schema, migration_id=failed_m2.migration_id)
    # Active RUNNING lock causes UniqueViolationError -> MigrationLockError on begin_rollback
    dummy_plan = pgm.compile_plan((), schema=pg_db.schema, version="20261210_999999", title="lock")
    await acquire_running(
        pg_db,
        target_schema=pg_db.schema,
        plan=dummy_plan,
        mode=MigrationModeEnum.SYNC,
        parent_version=None,
        start_detail="hold lock",
    )
    with pytest.raises(pgm.MigrationLockError, match="Another migration is currently running"):
        await begin_rollback(
            pg_db, target_schema=pg_db.schema, migration_id=applied[0].migration_id
        )
    # Nonexistent migration_id exercises complete_rollback's dml_match:zero_rows branch cleanly
    with pytest.raises(ForeignKeyViolationError):
        await complete_rollback(pg_db, migration_id=999_999_999, duration_ms=0, detail="missing")


async def test_cli_rollback_dry_run_execute_and_errors(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # Empty history rollback dry-run & execute
    rc = await pgm.run_cli(["rollback", "--dry-run", *common])
    assert rc == 0
    assert "Nothing to roll back." in capsys.readouterr().out

    rc = await pgm.run_cli(["rollback", *common])
    assert rc == 0
    assert "Nothing to roll back." in capsys.readouterr().out

    # Invalid flag combo (--steps + --to) exits 1 cleanly
    rc = await pgm.run_cli(["rollback", "--steps", "1", "--to", "v1", *common])
    assert rc == 1
    assert "at most one" in capsys.readouterr().err

    # Sync via CLI, then dry-run rollback (text & --json), then execute rollback --json
    rc = await pgm.run_cli(["sync", "--title", "cli_rb_init", *common, "--json"])
    assert rc == 0
    capsys.readouterr()

    rc = await pgm.run_cli(["rollback", "--dry-run", *common])
    assert rc == 0
    assert "Rollback " in capsys.readouterr().out

    rc = await pgm.run_cli(["rollback", "--dry-run", "--json", *common])
    assert rc == 0
    dry_json = json.loads(capsys.readouterr().out)
    assert len(dry_json) == 1
    assert dry_json[0]["title"] == "cli_rb_init"

    rc = await pgm.run_cli(["rollback", "--steps", "1", "--allow-destructive", "--json", *common])
    assert rc == 0
    exec_json = json.loads(capsys.readouterr().out)
    assert len(exec_json) == 1
    assert exec_json[0]["status"] == "ROLLED_BACK"

    # Re-sync and test text output of executed rollback
    rc = await pgm.run_cli(["sync", "--title", "cli_rb_second", *common])
    assert rc == 0
    capsys.readouterr()
    rc = await pgm.run_cli(["rollback", "--steps", "1", "--allow-destructive", *common])
    assert rc == 0
    assert "Rolled back 1 migration(s):" in capsys.readouterr().out
