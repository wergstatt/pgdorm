"""Live PostgreSQL tests for `render --from-empty`, `plan --sql`, and `upgrade --dry-run`."""

import json
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._exec as pgm_exec
from pgdorm.runtime import ReadPool
from pgdorm.testing import PgContainerInfo, TestDB

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_render_from_empty_online_plan_sql_and_upgrade_dry_run_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert pg_db.schema is not None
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

    # 1. `plan --sql` and `plan --sql --check` (exit 2 when pending, exit 0 when clean)
    rc, sql_out, err = await _invoke(capsys, "plan", "--sql", "--check", *common)
    assert rc == 2, err
    assert "CREATE TABLE" in sql_out
    assert ";" in sql_out
    assert "[1]" not in sql_out

    # `--json` + `--sql` conflict fails cleanly
    rc_bad, _, err_bad = await _invoke(capsys, "plan", "--sql", "--json", *common)
    assert rc_bad == 1
    assert "--json and --sql" in err_bad

    # 2. Online `migration render --from-empty` PG-canonicalizes and seals `after_snapshot_hash`
    migs_dir = tmp_path / "migs"
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "init_online",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    written = list(migs_dir.glob("*_init_online.py"))
    assert len(written) == 1
    src = written[0].read_text(encoding="utf-8")
    assert "after_snapshot_hash=" in src
    assert "before_snapshot_hash=" not in src

    # Add a second migration with non-TX concurrent index + destructive DropColumn.
    init_mig = pgdm.discover_migrations(migs_dir)[0]
    m2_path = migs_dir / "20990101_aaaaaa_add_idx_and_drop.py"
    m2_path.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        "async def _note_step(_tx: pgd.Transaction) -> None:\n"
        "    return None\n\n"
        "M_SECOND = pgdm.Migration(\n"
        "    version='20990101_aaaaaa',\n"
        "    title='add_idx_and_drop',\n"
        "    ops=(\n"
        "        pgdm.AddColumn(\n"
        "            table='account',\n"
        "            column=pgdm.ColumnSnapshot(name='tag', pg_type='text', nullable=True),\n"
        "        ),\n"
        "        pgdm.CreateIndex(\n"
        "            table='account',\n"
        "            index=pgdm.IndexSnapshot(name='ix_account_tag', columns=('tag',)),\n"
        "        ),\n"
        "        pgdm.RunPython(name='note_step', fn=_note_step),\n"
        "        pgdm.DropColumn(table='account', column='tag'),\n"
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )

    # 3. `upgrade --sql` and `--check` without `--dry-run` fail cleanly without running DDL
    rc_err, _, err_msg = await _invoke(
        capsys, "migration", "upgrade", "--sql", "--dir", str(migs_dir), *common
    )
    assert rc_err == 1
    assert "--sql requires --dry-run" in err_msg

    rc_chk, _, err_chk = await _invoke(
        capsys, "migration", "upgrade", "--check", "--dir", str(migs_dir), *common
    )
    assert rc_chk == 1
    assert "--check requires --dry-run" in err_chk

    # `--dry-run --sql --json` conflict fails cleanly
    rc_cfl, _, err_cfl = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--dry-run",
        "--sql",
        "--json",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc_cfl == 1
    assert "--json and --sql" in err_cfl

    # 4. `upgrade --dry-run` (text, --json, --sql, --to) leaves DB untouched (0 ledger/tables).
    rc, text_dry, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert init_mig.slug in text_dry
    assert "20990101_aaaaaa_add_idx_and_drop" in text_dry
    assert "(tx):" in text_dry
    assert "(non-tx):" in text_dry
    assert "-- RunPython: note_step" in text_dry
    assert "HAZARD [DESTRUCTIVE]" in text_dry

    rc, json_dry, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--json", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    dry_data = json.loads(json_dry)
    assert dry_data["dry_run"] is True
    assert len(dry_data["migrations"]) == 2
    assert any(not g["transactional"] for g in dry_data["migrations"][1]["groups"])

    rc, sql_dry, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--dry-run",
        "--sql",
        "--to",
        init_mig.version,
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    assert f"-- Migration: {init_mig.slug}" in sql_dry
    assert "20990101_aaaaaa" not in sql_dry

    # Verify dry-run wrote ZERO tables and ZERO _pgdm records
    assert await pgdm.migration_history(pg_db, schema=pg_db.schema) == []
    live_snap = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert live_snap.tables == {}

    # Read-only plan_upgrade also runs directly on ReadPool (zero write pool required).
    assert pg_db.dsn is not None
    ro_pool = await ReadPool.connect(pg_db.dsn, max_size=2)
    try:
        ro_plan = await pgm_exec.plan_upgrade(
            ro_pool, pgdm.discover_migrations(migs_dir), schema=pg_db.schema
        )
        assert not ro_plan.is_empty
    finally:
        await ro_pool.close()

    # Unknown `--to` in plan_upgrade raises MigrationError cleanly
    with pytest.raises(pgdm.MigrationError, match="Unknown target migration version"):
        await pgm_exec.plan_upgrade(
            pg_db,
            pgdm.discover_migrations(migs_dir),
            schema=pg_db.schema,
            to="19990101_aaaaaa",
        )

    # A SYNC record does not hide pending VERSIONED migrations in plan_upgrade().
    migs_loaded = pgdm.discover_migrations(migs_dir)
    await pgdm.ensure_pgdorm_schema(pg_db)
    # Seed an applied SYNC row with a far-future version; plan_upgrade must still show both migs.
    await pg_db.execute(
        pgd.insert(pgdm.MigrationRecord).values(
            pgdm.MigrationRecord(
                target_schema=pg_db.schema,
                version="20991231_zzzzzz",
                title="future_sync",
                migration_mode_type_id=pgdm.MigrationMode.SYNC,
                migration_status_type_id=pgdm.MigrationStatus.APPLIED,
                checksum=migs_loaded[0].checksum,
            )
        )
    )
    after_sync_dry = await pgm_exec.plan_upgrade(pg_db, migs_loaded, schema=pg_db.schema)
    assert [m.migration.version for m in after_sync_dry.migrations] == [
        m.version for m in migs_loaded
    ]
    await pg_db.drop_schema("_pgdm", cascade=True)

    # MigrationApp.baseline(as_of="<version>") enforces after_snapshot_hash on matched migration.
    app_with_init = pgdm.MigrationApp(
        schema=pg_db.schema,
        schemas=(pg_db.schema,),
        migrations=(init_mig,),
    )
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await app_with_init.baseline(pg_db, schema=pg_db.schema, as_of=init_mig.version)

    # 5. Apply the rendered initial migration (proves online --from-empty hash matches PG).
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--to",
        init_mig.version,
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err

    # `plan --sql --check` now exits 0 with empty SQL output
    rc, sql_clean, err = await _invoke(capsys, "plan", "--sql", "--check", *common)
    assert rc == 0, err
    assert sql_clean == ""

    # And `upgrade --dry-run` shows only the remaining second migration
    rc, rem_out, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert init_mig.slug not in rem_out
    assert "20990101_aaaaaa_add_idx_and_drop" in rem_out

    # Apply the second migration (with --allow-destructive), then dry-run reports 0 pending
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--allow-destructive",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    rc, empty_dry_out, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert "No pending migrations (0 steps)." in empty_dry_out
    del monkeypatch
