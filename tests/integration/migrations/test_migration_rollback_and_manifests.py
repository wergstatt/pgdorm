"""Live PG 19 integration tests for tamper-sealed JSON manifests and ledger-backed rollbacks."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.migrate._catalog import MigrationModeEnum
from pgdorm.migrate._exec import acquire_running, begin_rollback, complete_rollback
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
    with pytest.raises(pg.ForeignKeyViolationError):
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


async def test_chained_rename_alter_default_rollback_drift_and_tampered_manifests(
    pg_db: TestDB, tmp_path: Path
) -> None:
    region, _, _ = _local_dorm_snapshots()
    s = pg_db.schema
    empty = await pgm.introspect_schema(pg_db, s)

    m1_ops = (pgm.CreateTable(table=region),)
    s1 = pgm.apply_ops(empty, m1_ops)
    p1 = pgm.compile_plan(
        m1_ops,
        schema=s,
        version="20261210_310001",
        title="init_region",
        current_snapshot=empty,
        target_snapshot=s1,
    )
    m2_ops = (
        pgm.RenameTable(old_name="region", new_name="zone"),
        pgm.RenameColumn(table="zone", old_name="name", new_name="label"),
        pgm.AlterColumnType(
            table="zone", column="label", old_type="text", new_type="character varying(120)"
        ),
        pgm.SetColumnDefault(table="zone", column="label", default_sql="'unnamed'"),
    )
    s2 = pgm.apply_ops(s1, m2_ops)
    p2 = pgm.compile_plan(
        m2_ops,
        schema=s,
        version="20261210_310002",
        title="rename_and_alter_chain",
        current_snapshot=s1,
        target_snapshot=s2,
    )
    m3_ops = (
        pgm.SetColumnDefault(table="zone", column="label", default_sql="'zone_default'"),
        pgm.AlterColumnType(
            table="zone",
            column="label",
            old_type="character varying(120)",
            new_type="character varying(200)",
        ),
    )
    s3 = pgm.apply_ops(s2, m3_ops)
    p3 = pgm.compile_plan(
        m3_ops,
        schema=s,
        version="20261210_310003",
        title="widen_and_redefault",
        current_snapshot=s2,
        target_snapshot=s3,
    )

    # Tampered before_snapshot_hash in manifest is rejected before any DDL executes
    tampered_before_dir = tmp_path / "tampered_before"
    tampered_before_dir.mkdir()
    raw_p1 = pgm.render_migration_json(p1)
    bad_p1 = json.loads(raw_p1)
    bad_p1["before_snapshot_hash"] = "0" * 64
    (tampered_before_dir / f"{p1.slug}.json").write_text(json.dumps(bad_p1), encoding="utf-8")
    tampered_m1 = pgm.discover_migrations(tampered_before_dir)
    with pytest.raises(pgm.DriftError, match="Snapshot hash mismatch"):
        await pgm.upgrade_schema(pg_db, tampered_m1, schema=s)
    assert (await pgm.introspect_schema(pg_db, s)).tables == frozendict()

    # Out-of-order chain hashes in a directory fail discovery with HistoryDivergenceError
    broken_dir = tmp_path / "broken_chain"
    broken_dir.mkdir()
    (broken_dir / f"{p1.slug}.json").write_text(raw_p1, encoding="utf-8")
    (broken_dir / f"{p3.slug}.json").write_text(pgm.render_migration_json(p3), encoding="utf-8")
    with pytest.raises(pgm.HistoryDivergenceError, match="snapshot chain broken"):
        pgm.discover_migrations(broken_dir)

    # Valid BOM-prefixed JSON chain: upgrade -> multi-step rollback -> check_drift -> re-upgrade
    chain_dir = tmp_path / "valid_chain"
    chain_dir.mkdir()
    (chain_dir / f"{p1.slug}.json").write_bytes(b"\xef\xbb\xbf" + raw_p1.encode("utf-8"))
    (chain_dir / f"{p2.slug}.json").write_text(pgm.render_migration_json(p2), encoding="utf-8")
    (chain_dir / f"{p3.slug}.json").write_text(pgm.render_migration_json(p3), encoding="utf-8")
    discovered = pgm.discover_migrations(chain_dir)

    await pgm.upgrade_schema(
        pg_db, discovered, schema=s, allow_breaking=True, allow_destructive=True
    )
    rolled = await pgm.rollback_schema(
        pg_db, steps=2, schema=s, allow_breaking=True, allow_destructive=True
    )
    assert [r.version for r in rolled] == [p3.version, p2.version]
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    reapplied = await pgm.upgrade_schema(
        pg_db, discovered, schema=s, allow_breaking=True, allow_destructive=True
    )
    assert [r.version for r in reapplied] == [p2.version, p3.version]
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync


async def test_programmable_object_overwrite_and_drop_rollbacks(pg_db: TestDB) -> None:
    region, _, _ = _local_dorm_snapshots()
    s = pg_db.schema

    # 1. Standalone function (no tables yet!) overwrite & rollback with named vs type-only args
    fn_v1 = (
        f'CREATE OR REPLACE FUNCTION "{s}".scale_val(x integer) RETURNS integer '
        "LANGUAGE sql IMMUTABLE AS $$ SELECT x * 2 $$"
    )
    fn_v2 = (
        f'CREATE OR REPLACE FUNCTION "{s}".scale_val(x integer) RETURNS integer '
        "LANGUAGE sql IMMUTABLE AS $$ SELECT x * 5 $$"
    )
    m_fn1 = pgm.Migration(
        version="20261210_320001",
        title="create_fn_v1",
        ops=(
            pgm.CreateOrReplaceFunction(
                schema=s, name="scale_val", identity_args="integer", definition=fn_v1
            ),
        ),
    )
    m_fn2 = pgm.Migration(
        version="20261210_320002",
        title="replace_fn_v2",
        ops=(
            pgm.CreateOrReplaceFunction(
                schema=s, name="scale_val", identity_args="int", definition=fn_v2
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m_fn1, m_fn2), schema=s)
    val_v2 = await pg_db.one(
        pg.select_expr(pg.func(f"{s}.scale_val", pg.cast(pg.lit(7), "int4"), returns=int))
    )
    assert val_v2[0] == 35

    await pgm.rollback_schema(pg_db, steps=1, schema=s)
    val_v1 = await pg_db.one(
        pg.select_expr(pg.func(f"{s}.scale_val", pg.cast(pg.lit(7), "int4"), returns=int))
    )
    assert val_v1[0] == 14
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # 2. View + Trigger + Function with tables: overwrite and drop rollbacks restore v1 cleanly
    trg_fn = (
        f'CREATE OR REPLACE FUNCTION "{s}".trg_region_noop() RETURNS trigger '
        "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$"
    )
    trg_v1 = (
        f'CREATE TRIGGER trg_region_audit BEFORE INSERT ON "{s}".region '
        f'FOR EACH ROW EXECUTE FUNCTION "{s}".trg_region_noop()'
    )
    trg_v2 = (
        f'CREATE OR REPLACE TRIGGER trg_region_audit AFTER INSERT ON "{s}".region '
        f'FOR EACH ROW EXECUTE FUNCTION "{s}".trg_region_noop()'
    )
    m_obj1 = pgm.Migration(
        version="20261210_320003",
        title="create_view_and_trigger_v1",
        ops=(
            pgm.CreateTable(table=region),
            pgm.CreateOrReplaceView(
                schema=s,
                name="v_region_codes",
                definition=f'SELECT region_id, code FROM "{s}".region',
            ),
            pgm.CreateOrReplaceFunction(
                schema=s, name="trg_region_noop", identity_args="", definition=trg_fn
            ),
            pgm.CreateOrReplaceTrigger(
                schema=s, table="region", name="trg_region_audit", definition=trg_v1
            ),
        ),
    )
    m_obj2 = pgm.Migration(
        version="20261210_320004",
        title="replace_view_and_trigger_v2",
        ops=(
            pgm.CreateOrReplaceView(
                schema=s,
                name="v_region_codes",
                definition=f"SELECT region_id, code FROM \"{s}\".region WHERE code <> ''",
            ),
            pgm.CreateOrReplaceTrigger(
                schema=s, table="region", name="trg_region_audit", definition=trg_v2
            ),
        ),
    )
    m_obj3 = pgm.Migration(
        version="20261210_320005",
        title="drop_trigger_and_fn",
        ops=(
            pgm.DropTrigger(schema=s, table="region", name="trg_region_audit"),
            pgm.DropFunction(schema=s, name="scale_val", identity_args="integer"),
        ),
    )
    await pgm.upgrade_schema(
        pg_db, (m_fn1, m_obj1, m_obj2, m_obj3), schema=s, allow_destructive=True
    )

    # Rollback M_obj3 restores dropped trigger and dropped function
    await pgm.rollback_schema(pg_db, steps=1, schema=s)
    snap_after_drop_rb = await pgm.introspect_schema(pg_db, s)
    assert any(tr.name == "trg_region_audit" for tr in snap_after_drop_rb.triggers)
    assert any(fn.name == "scale_val" for fn in snap_after_drop_rb.functions)
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # Rollback M_obj2 restores v1 view and v1 BEFORE INSERT trigger without 42710 collision
    await pgm.rollback_schema(pg_db, steps=1, schema=s)
    snap_v1 = await pgm.introspect_schema(pg_db, s)
    assert len(snap_v1.views) == 1
    assert "WHERE" not in snap_v1.views[0].definition.upper()
    assert len(snap_v1.triggers) == 1
    assert "BEFORE INSERT" in snap_v1.triggers[0].definition.upper()
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync


async def test_concurrent_index_ordering_two_phase_fk_and_rls_rollbacks(pg_db: TestDB) -> None:
    region, dorm, _ = _local_dorm_snapshots()
    s = pg_db.schema
    dorm_no_fk = replace(dorm, foreign_keys=())
    fk = dorm.foreign_keys[0]

    # 1. Online CONCURRENTLY index drop executes BEFORE DropColumn on rollback (including PgBouncer)
    m1 = pgm.Migration(
        version="20261210_330001",
        title="init_region_dorm_no_fk",
        ops=(
            pgm.CreateTable(table=region),
            pgm.CreateTable(table=dorm_no_fk),
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(name="ix_reg_a", columns=("name",)),
            ),
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(name="ix_reg_b", columns=("code",)),
            ),
        ),
    )
    m2 = pgm.Migration(
        version="20261210_330002",
        title="add_col_and_concurrent_idx",
        ops=(
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="tag", pg_type="text", nullable=True),
            ),
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(name="ix_region_tag", columns=("tag",)),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m1, m2), schema=s, policy=pgm.MigrationPolicy(online=True))
    rb_idx = await pgm.rollback_schema(
        pg_db, steps=1, schema=s, allow_destructive=True, options=pgm.RollbackOptions(online=True)
    )
    steps_m2 = await pgm.migration_steps(pg_db, migration_id=rb_idx[0].migration_id)
    assert [st.op_kind for st in steps_m2[-2:]] == ["drop_index", "drop_column"]
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # 2. DropIndex CONCURRENTLY + RenameIndex preserves barrier order forward and on rollback
    m3 = pgm.Migration(
        version="20261210_330003",
        title="drop_idx_then_rename",
        ops=(
            pgm.DropIndex(table="region", name="ix_reg_a"),
            pgm.RenameIndex(table="region", old_name="ix_reg_b", new_name="ix_reg_a"),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m1, m3), schema=s, policy=pgm.MigrationPolicy(online=True))
    await pgm.rollback_schema(pg_db, steps=1, schema=s, options=pgm.RollbackOptions(online=True))
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # 3. Two-phase AddForeignKey (NOT VALID + VALIDATE) rollback & DropConstraint two-phase rollback
    m4 = pgm.Migration(
        version="20261210_330004",
        title="add_fk_online",
        ops=(pgm.AddForeignKey(table="dormitory", fk=fk),),
    )
    applied_fk = await pgm.upgrade_schema(
        pg_db, (m1, m4), schema=s, policy=pgm.MigrationPolicy(online=True)
    )
    fk_steps = await pgm.migration_steps(pg_db, migration_id=applied_fk[0].migration_id)
    assert [st.op_kind for st in fk_steps] == ["add_foreign_key", "validate_constraint"]
    await pgm.rollback_schema(pg_db, steps=1, schema=s, allow_breaking=True)
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    await pgm.upgrade_schema(pg_db, (m1, m4), schema=s, policy=pgm.MigrationPolicy(online=True))
    m5 = pgm.Migration(
        version="20261210_330005",
        title="drop_fk_for_rollback",
        ops=(
            pgm.DropConstraint(
                table="dormitory", name=fk.name, constraint_kind=pgm.enums.ConstraintKind.FK
            ),
        ),
    )
    await pgm.upgrade_schema(
        pg_db, (m1, m4, m5), schema=s, allow_breaking=True, policy=pgm.MigrationPolicy(online=True)
    )
    await pgm.rollback_schema(pg_db, steps=1, schema=s, options=pgm.RollbackOptions(online=True))
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # 4. DisableRls + RevokeSchema rollback restores RLS/FORCE/Grant; DropPolicy is irreversible
    m6 = pgm.Migration(
        version="20261210_330006",
        title="enable_rls_and_grant",
        ops=(
            pgm.EnableRls(table="region", force=True),
            pgm.CreatePolicy(table="region", name="p_reg_iso", using_sql="true"),
            pgm.GrantSchema(schema=s, role="pg_read_all_data"),
        ),
    )
    m7 = pgm.Migration(
        version="20261210_330007",
        title="disable_rls_and_revoke",
        ops=(
            pgm.DisableRls(table="region", disable=True, no_force=True),
            pgm.RevokeSchema(schema=s, role="pg_read_all_data"),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m1, m4, m6, m7), schema=s, allow_breaking=True)
    await pgm.rollback_schema(pg_db, steps=1, schema=s)
    snap_rls = await pgm.introspect_schema(pg_db, s)
    assert snap_rls.tables["region"].rls_enabled is True
    assert snap_rls.tables["region"].rls_forced is True
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    m8 = pgm.Migration(
        version="20261210_330008",
        title="drop_policy_reversible",
        ops=(pgm.DropPolicy(table="region", name="p_reg_iso"),),
    )
    await pgm.upgrade_schema(pg_db, (m1, m4, m6, m8), schema=s, allow_breaking=True)
    rb_plan = await pgm.plan_rollback(pg_db, steps=1, schema=s)
    assert len(rb_plan) == 1
    await pgm.rollback_schema(pg_db, steps=1, schema=s)
    snap_restored = await pgm.introspect_schema(pg_db, s)
    assert any(p.name == "p_reg_iso" for p in snap_restored.tables["region"].policies)


async def test_run_python_failure_concurrent_rollback_toctou_and_root_extensions(
    pg_db: TestDB,
) -> None:
    region, dorm, _ = _local_dorm_snapshots()
    s = pg_db.schema

    # 1. Root Python migration (before_snapshot_hash=None) rolls back cleanly with pre-existing exts
    m_root = pgm.Migration(
        version="20261210_340001",
        title="root_region_and_ext",
        ops=(pgm.CreateExtension(name="pg_trgm"), pgm.CreateTable(table=region)),
    )
    await pgm.upgrade_schema(pg_db, (m_root,), schema=s)
    rb_root = await pgm.rollback_schema(pg_db, steps=1, schema=s, allow_destructive=True)
    assert [r.version for r in rb_root] == [m_root.version]
    assert (await pgm.introspect_schema(pg_db, s)).tables == frozendict()

    # 2. Deterministic concurrent rollback lease contention & TOCTOU superseded-migration guard
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fwd_hold(tx: pg.Transaction) -> None:
        del tx

    async def rev_hold(tx: pg.Transaction) -> None:
        del tx
        entered.set()
        await release.wait()

    m1 = pgm.Migration(
        version="20261210_340002", title="m1_region", ops=(pgm.CreateTable(table=region),)
    )
    m2 = pgm.Migration(
        version="20261210_340003",
        title="m2_dorm_hold",
        ops=(
            pgm.CreateTable(table=dorm),
            pgm.RunPython(name="hold", fn=fwd_hold, reverse_fn=rev_hold),
        ),
    )
    applied = await pgm.upgrade_schema(pg_db, (m1, m2), schema=s)

    async def _contender() -> None:
        await entered.wait()
        try:
            with pytest.raises(
                pgm.MigrationLockError, match="Another migration is currently running"
            ):
                await pgm.rollback_schema(
                    pg_db, steps=1, schema=s, migrations=(m1, m2), allow_destructive=True
                )
        finally:
            release.set()

    rb_holder, _ = await asyncio.gather(
        pgm.rollback_schema(pg_db, steps=1, schema=s, migrations=(m1, m2), allow_destructive=True),
        _contender(),
    )
    assert [r.version for r in rb_holder] == [m2.version]

    # Re-apply M2 so M1 is superseded -> begin_rollback(M1) MUST raise MigrationLockError.
    # Also apply a revision in a sibling schema so target_schema isolation is exercised.
    other_sch = f"{s}_sibling"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=other_sch, if_not_exists=True))
    try:
        await pgm.upgrade_schema(pg_db, (m1,), schema=other_sch)
        await pgm.upgrade_schema(pg_db, (m1, m2), schema=s)
        with pytest.raises(pgm.MigrationLockError, match="no longer in APPLIED state"):
            await begin_rollback(pg_db, target_schema=s, migration_id=applied[0].migration_id)
    finally:
        await pgm.apply_ddl(pg_db, pgm.DropSchema(schema=other_sch, if_exists=True, cascade=True))

    # 3. RunPython without reverse_fn, failing single-tx reverse_fn, and failing multi-group reverse
    async def fwd_add_col(tx: pg.Transaction) -> None:
        await pgm.apply_ddl(
            tx,
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="py_note", pg_type="text", nullable=True),
            ),
            schema=s,
        )

    async def rev_boom(tx: pg.Transaction) -> None:
        await pgm.apply_ddl(tx, pgm.DropColumn(table="region", column="py_note"), schema=s)
        raise RuntimeError("reverse_fn failure")

    async def fwd_noop(tx: pg.Transaction) -> None:
        del tx

    m3_oneway = pgm.Migration(
        version="20261210_340004",
        title="py_no_reverse",
        ops=(pgm.RunPython(name="oneway", fn=fwd_noop),),
    )
    await pgm.upgrade_schema(pg_db, (m1, m2, m3_oneway), schema=s)
    with pytest.raises(pgm.IrreversibleMigrationError, match="no reverse_fn"):
        await pgm.plan_rollback(pg_db, steps=1, schema=s, migrations=(m1, m2, m3_oneway))

    m4_single = pgm.Migration(
        version="20261210_340005",
        title="py_fail_single",
        ops=(pgm.RunPython(name="py_fail", fn=fwd_add_col, reverse_fn=rev_boom),),
    )
    await pgm.upgrade_schema(pg_db, (m1, m2, m3_oneway, m4_single), schema=s)
    with pytest.raises(RuntimeError, match="reverse_fn failure"):
        await pgm.rollback_schema(
            pg_db, steps=1, schema=s, migrations=(m1, m2, m3_oneway, m4_single)
        )
    # Single-tx rollback rolled back atomically: column still present and ledger restored APPLIED
    assert "py_note" in (await pgm.introspect_schema(pg_db, s)).tables["region"].column_map()
    hist_single = await pgm.migration_history(pg_db, schema=s)
    assert hist_single[-1].migration_status_type_id is pgm.MigrationStatus.APPLIED

    m5_multi = pgm.Migration(
        version="20261210_340006",
        title="py_fail_multi",
        ops=(
            pgm.RunPython(name="py_noop_fail", fn=fwd_noop, reverse_fn=rev_boom),
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="extra_col", pg_type="text", nullable=True),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, (m1, m2, m3_oneway, m4_single, m5_multi), schema=s)
    with pytest.raises(RuntimeError, match="reverse_fn failure"):
        await pgm.rollback_schema(
            pg_db,
            steps=1,
            schema=s,
            migrations=(m1, m2, m3_oneway, m4_single, m5_multi),
            allow_destructive=True,
        )
    # Multi-group partial failure leaves FAILED row and blocks future rollbacks
    hist_multi = await pgm.migration_history(pg_db, schema=s)
    assert hist_multi[-1].migration_status_type_id is pgm.MigrationStatus.FAILED
    with pytest.raises(pgm.HistoryDivergenceError, match="Dirty failed migration"):
        await pgm.plan_rollback(
            pg_db, steps=1, schema=s, migrations=(m1, m2, m3_oneway, m4_single, m5_multi)
        )


async def test_after_snapshot_hash_gist_default_opclass_and_mid_class_add_column(
    pg_db: TestDB,
) -> None:
    from pgdorm.model import auto_nn_ident

    s = pg_db.schema
    empty = await pgm.introspect_schema(pg_db, s)

    # 0. When pg_trgm is not yet installed, canonicalization preserves gin_trgm_ops without error.
    trgm_tbl = pgm.TableSnapshot(
        name="trgm_probe",
        columns=(
            pgm.ColumnSnapshot(
                name="trgm_probe_id",
                pg_type="bigint",
                nullable=False,
                primary_key=True,
                identity=True,
            ),
            pgm.ColumnSnapshot(name="label", pg_type="text", nullable=False),
        ),
        primary_key_columns=("trgm_probe_id",),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_trgm_probe_label",
                columns=("label",),
                using="gin",
                opclass="gin_trgm_ops",
            ),
        ),
    )
    canon_trgm = await pgm.canonicalize_snapshot_with_pg(
        pg_db,
        pgm.SchemaSnapshot(schema=s, tables={"trgm_probe": trgm_tbl}),
        installed_extensions=frozenset(),
    )
    assert canon_trgm.tables["trgm_probe"].indexes[0].opclass == "gin_trgm_ops"

    # 1. Table with GiST default opclass ("inet_ops") on cidr/inet columns:
    #    canonicalization strips PG's default opclass so after_snapshot_hash matches live PG
    #    and subsequent diffs produce zero spurious index churn.
    net_tbl = pgm.TableSnapshot(
        name="network_prefix",
        columns=(
            pgm.ColumnSnapshot(
                name="network_prefix_id",
                pg_type="bigint",
                nullable=False,
                primary_key=True,
                identity=True,
            ),
            pgm.ColumnSnapshot(name="prefix", pg_type="cidr", nullable=False),
            pgm.ColumnSnapshot(name="gateway", pg_type="inet", nullable=True),
            pgm.ColumnSnapshot(
                name="description", pg_type="text", nullable=False, default_sql="''"
            ),
        ),
        primary_key_columns=("network_prefix_id",),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_network_prefix_prefix_gist",
                columns=("prefix",),
                using="gist",
                opclass="inet_ops",
            ),
            pgm.IndexSnapshot(
                name="ix_network_prefix_gateway_gist",
                columns=("gateway",),
                using="gist",
                opclass="inet_ops",
            ),
        ),
    )
    raw_v1 = pgm.SchemaSnapshot(schema=s, tables={"network_prefix": net_tbl})
    canon_v1 = await pgm.canonicalize_snapshot_with_pg(
        pg_db, raw_v1, installed_extensions=frozenset(empty.extensions)
    )
    assert all(ix.opclass is None for ix in canon_v1.tables["network_prefix"].indexes)

    ops_v1 = pgm.diff_snapshots(empty, raw_v1, canonical_desired=canon_v1)
    after_v1 = replace(canon_v1, extensions=empty.extensions)
    plan_v1 = pgm.compile_plan(
        ops_v1,
        schema=s,
        version="20261210_510001",
        title="create_network_prefix",
        current_snapshot=empty,
        target_snapshot=after_v1,
    )
    m1 = pgm.Migration(
        version=plan_v1.version,
        title=plan_v1.title,
        ops=plan_v1.ops,
        before_snapshot_hash=plan_v1.before_snapshot_hash,
        after_snapshot_hash=plan_v1.after_snapshot_hash,
    )
    applied1 = await pgm.upgrade_schema(pg_db, (m1,), schema=s)
    assert len(applied1) == 1

    live_v1 = await pgm.introspect_schema(pg_db, s)
    assert pgm.diff_snapshots(live_v1, raw_v1, canonical_desired=canon_v1) == ()
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # 2. Adding nullable + NOT NULL (with default + named constraint) columns in the MIDDLE
    #    of the table snapshot must match live PG's appended ADD COLUMN order.
    mid_nn_col = pgm.ColumnSnapshot(
        name="priority_weight",
        pg_type="bigint",
        nullable=False,
        not_null_constraint=auto_nn_ident("network_prefix", "priority_weight"),
        default_sql="1",
    )
    mid_null_col = pgm.ColumnSnapshot(
        name="certified_by",
        pg_type="character varying(250)",
        nullable=True,
    )
    net_tbl_v2 = replace(
        net_tbl,
        columns=(
            net_tbl.columns[0],
            mid_nn_col,
            mid_null_col,
            *net_tbl.columns[1:],
        ),
    )
    raw_v2 = pgm.SchemaSnapshot(schema=s, tables={"network_prefix": net_tbl_v2})
    canon_v2 = await pgm.canonicalize_snapshot_with_pg(
        pg_db, raw_v2, installed_extensions=frozenset(live_v1.extensions)
    )
    ops_v2 = pgm.diff_snapshots(live_v1, raw_v2, canonical_desired=canon_v2)
    assert len(ops_v2) == 2
    after_v2 = replace(canon_v2, extensions=live_v1.extensions)
    plan_v2 = pgm.compile_plan(
        ops_v2,
        schema=s,
        version="20261210_510002",
        title="add_mid_columns",
        current_snapshot=live_v1,
        target_snapshot=after_v2,
    )
    m2 = pgm.Migration(
        version=plan_v2.version,
        title=plan_v2.title,
        ops=plan_v2.ops,
        before_snapshot_hash=plan_v2.before_snapshot_hash,
        after_snapshot_hash=plan_v2.after_snapshot_hash,
    )
    applied2 = await pgm.upgrade_schema(pg_db, (m1, m2), schema=s)
    assert [r.version for r in applied2] == ["20261210_510002"]

    live_v2 = await pgm.introspect_schema(pg_db, s)
    assert live_v2.canonical_hash() == m2.after_snapshot_hash
    assert pgm.diff_snapshots(live_v2, raw_v2, canonical_desired=canon_v2) == ()
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync

    # Rollback + re-apply verifies hash symmetry in both directions
    rolled = await pgm.rollback_schema(
        pg_db, steps=1, schema=s, migrations=(m1, m2), allow_destructive=True
    )
    assert [r.version for r in rolled] == ["20261210_510002"]
    reapplied = await pgm.upgrade_schema(pg_db, (m1, m2), schema=s)
    assert [r.version for r in reapplied] == ["20261210_510002"]
    assert (await pgm.check_drift(pg_db, schema=s)).in_sync
