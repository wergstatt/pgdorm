import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
import pgdorm.migrate._plan as pgm_plan
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_cli_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = tmp_path / "pyproject.toml"
    cfg.write_text(
        '[tool.pgdorm]\napp = "tests.integration.migrations.schema:CLI_APP"\n',
        encoding="utf-8",
    )
    common = [
        "--config",
        str(cfg),
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # 1. Dry-run plan (--json and human-readable)
    rc, out, err = await _invoke(capsys, "plan", *common, "--json")
    assert rc == 0, err
    plan_data = json.loads(out)
    assert len(plan_data["steps"]) > 0

    rc, out, err = await _invoke(capsys, "plan", *common)
    assert rc == 0, err
    assert "[1]" in out

    # 2. Render tamper-sealed JSON (default) and Python (--format python / --var-name) migrations
    rc, out, err = await _invoke(capsys, "migration", "render", "--title", "cli_init", *common)
    assert rc == 0, err
    rendered_mig = pgm.Migration.from_json(out)
    assert rendered_mig.title == "cli_init"
    assert rendered_mig.after_snapshot_hash is not None

    rc, out, err = await _invoke(
        capsys, "migration", "render", "--title", "cli_init", "--format", "python", *common
    )
    assert rc == 0, err
    assert "_CLI_INIT = pgm.Migration(" in out
    assert "title='cli_init'" in out

    out_dir = tmp_path / "rendered_migs"
    rc, out, err = await _invoke(
        capsys, "migration", "render", "--title", "cli_init", "--out-dir", str(out_dir), *common
    )
    assert rc == 0, err
    written = list(out_dir.glob("*_cli_init.json"))
    assert len(written) == 1
    assert "Wrote " in out

    # 3. Sync via CLI in JSON mode, then re-run on up-to-date schema
    rc, out, err = await _invoke(capsys, "sync", "--title", "cli_init", *common, "--json")
    assert rc == 0, err
    sync_data = json.loads(out)
    assert sync_data["status"] == "APPLIED"
    assert sync_data["title"] == "cli_init"
    assert sync_data["slug"].endswith("_cli_init")

    # Re-running sync and plan on an up-to-date schema reports no-op cleanly
    rc, out, err = await _invoke(capsys, "sync", "--title", "cli_noop", *common)
    assert rc == 0, err
    assert "Already up to date." in out

    rc, out, err = await _invoke(capsys, "plan", *common)
    assert rc == 0, err
    assert "0 steps" in out

    # 4. Status + History + Drift (both JSON and human-readable)
    rc, out, err = await _invoke(capsys, "status", *common, "--json")
    assert rc == 0, err
    status_data = json.loads(out)
    assert status_data["ledger_schema"] == "_pgdorm"
    assert status_data["in_sync"] is True
    assert status_data["pending_ops"] == 0

    rc, out, err = await _invoke(capsys, "status", *common)
    assert rc == 0, err
    assert "drift=clean" in out

    rc, out, err = await _invoke(capsys, "migration", "history", *common, "--json")
    assert rc == 0, err
    hist_json = json.loads(out)
    assert len(hist_json) == 1
    assert hist_json[0]["title"] == "cli_init"
    assert len(hist_json[0]["checksum"]) == 36

    rc, out, err = await _invoke(capsys, "migration", "history", *common)
    assert rc == 0, err
    assert "cli_init" in out
    assert hist_json[0]["checksum"][:8] in out

    rc, out, err = await _invoke(capsys, "drift", *common)
    assert rc == 0, err
    assert "in sync" in out

    # 5. Out-of-band DDL + unvalidated CHECK -> `drift` exits 2 (DRIFTED), `sync` blocked (BLOCKED)
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="account",
            column=pgm.ColumnSnapshot(name="cli_rogue", pg_type="text", nullable=True),
        ),
    )
    unval_plan = pgm.compile_plan(
        (
            pgm.AddCheck(
                table="account",
                check=pgm.CheckSnapshot(name="chk_cli_unval", expr_sql="length(email) > 0"),
            ),
        ),
        title="tmp",
        schema=pg_db.schema,
        online=True,
    )
    await pgm.execute_step(pg_db, unval_plan.steps[0])
    rc, out, err = await _invoke(capsys, "drift", *common, "--json")
    assert rc == 2
    assert json.loads(out)["in_sync"] is False

    rc, out, err = await _invoke(capsys, "drift", *common)
    assert rc == 2
    assert "Drift detected" in out
    assert "unvalidated_constraint" in out

    rc, out, err = await _invoke(capsys, "sync", "--title", "cli_blocked", *common)
    assert rc == 1
    assert "MigrationError:" in err


async def test_cli_baseline_upgrade_and_config_guards(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing app and missing DSN fail cleanly with exit code 1
    empty_cfg = tmp_path / "empty.toml"
    empty_cfg.write_text("", encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc, _, err = await _invoke(capsys, "status", "--config", str(empty_cfg))
    assert rc == 1
    assert "no app configured" in err

    rc, _, err = await _invoke(
        capsys,
        "status",
        "--config",
        str(tmp_path / "missing.toml"),
        "--app",
        "tests.integration.migrations.schema:CLI_MIGRATION_APP",
    )
    assert rc == 1
    assert "no DSN configured" in err

    # Invalid app targets fail loudly
    with pytest.raises(ValueError, match=r"module\.path:attr"):
        await pgm.run_cli(["status", "--app", "not_a_target", "--dsn", pg_db.dsn])
    with pytest.raises(TypeError, match="MigrationApp"):
        await pgm.run_cli(
            ["status", "--app", "tests.integration.migrations.schema:Account", "--dsn", pg_db.dsn]
        )

    # Adopt existing schema with `baseline`, then apply migration via `migration upgrade`
    from tests.integration.migrations.schema import Account, Order, OrderStatusType

    await pg_db.create_all(OrderStatusType, Account, Order)
    base_args = [
        "--app",
        "tests.integration.migrations.schema:CLI_MIGRATION_APP",
        f"--dsn={pg_db.dsn}",
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]
    # Unknown --as-of fails cleanly as MigrationError
    rc, _, err = await _invoke(capsys, "baseline", "--as-of", "20200101_aaaaaa", *base_args)
    assert rc == 1
    assert "MigrationError:" in err

    rc, out, err = await _invoke(capsys, "baseline", "--title", "cli_base", *base_args, "--json")
    assert rc == 0, err
    base_json = json.loads(out)
    assert base_json["title"] == "cli_base"
    assert pgm_plan.parse_migration_version(base_json["version"]) is not None

    # Duplicate baseline fails cleanly as MigrationError (outcome=FAILED)
    rc, _, err = await _invoke(capsys, "baseline", "--title", "cli_base_dup", *base_args)
    assert rc == 1
    assert "MigrationError:" in err

    rc, out, err = await _invoke(capsys, "migration", "upgrade", *base_args, "--json")
    assert rc == 0, err
    applied = json.loads(out)
    assert len(applied) == 1
    assert applied[0]["version"] == "20990101_aaaaaa"

    # Re-running upgrade in human-readable mode applies 0 migrations
    rc, out, err = await _invoke(capsys, "migration", "upgrade", *base_args)
    assert rc == 0, err
    assert "Applied 0 migration(s)." in out

    # Human-readable `plan` with hazards, human-readable `sync` blocked by UnsafeMigrationError,
    # and human-readable `sync` applying with `--allow-destructive`
    rc, out, err = await _invoke(capsys, "plan", *base_args)
    assert rc == 0, err
    assert "HAZARD [" in out

    rc, _, err = await _invoke(capsys, "sync", "--title", "drop_bio", "--allow-drift", *base_args)
    assert rc == 1
    assert "MigrationError:" in err

    rc, out, err = await _invoke(
        capsys, "sync", "--title", "drop_bio", "--allow-drift", "--allow-destructive", *base_args
    )
    assert rc == 0, err
    assert "Synced " in out

    # Also verify human-readable `baseline --as-of` output on an isolated sibling schema
    base_schema = f"{pg_db.schema}_cli_base"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=base_schema, if_not_exists=True))
    try:
        rc, out, err = await _invoke(
            capsys,
            "baseline",
            "--title",
            "cli_text",
            "--as-of",
            "20990101_aaaaaa",
            "--app",
            "tests.integration.migrations.schema:CLI_MIGRATION_APP",
            "--dsn",
            pg_db.dsn,
            "--schema",
            base_schema,
            "--pool-mode",
            pg_info.pool_mode,
        )
        assert rc == 0, err
        assert "Baselined" in out
        assert "20990101_aaaaaa_cli_text" in out
    finally:
        await pgm.apply_ddl(pg_db, pgm.DropSchema(schema=base_schema, if_exists=True, cascade=True))


async def test_cli_non_table_pgdorm_config_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_cfg = tmp_path / "pyproject.toml"
    bad_cfg.write_text('[tool]\npgdorm = "not-a-table"\n', encoding="utf-8")
    rc, _, _ = await _invoke(capsys, "status", "--config", str(bad_cfg))
    assert rc != 0


def test_cli_module_subprocess_smoke() -> None:
    res = subprocess.run(
        [sys.executable, "-m", "pgdorm.migrate", "--help"],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "pgdorm" in res.stdout
    assert "adopt" in res.stdout
    assert "migration" in res.stdout
    assert "objects" in res.stdout


async def test_cli_objects_sync_and_check(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".note (\n'
        "  note_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
        "  body TEXT NOT NULL\n"
        ");\n"
        f'CREATE OR REPLACE FUNCTION "{schema}".touch_note() RETURNS trigger '
        "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;\n"
        f'CREATE TRIGGER trg_touch BEFORE INSERT ON "{schema}".note '
        f'FOR EACH ROW EXECUTE FUNCTION "{schema}".touch_note();\n'
        f'CREATE OR REPLACE VIEW "{schema}".v_note AS SELECT note_id, body FROM "{schema}".note;',
    )
    app_mod = tmp_path / "cli_objects_app.py"
    app_mod.write_text(
        f"import pgdorm.migrate as pgm\nAPP = pgm.MigrationApp(schemas=({schema!r},), tables=())\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    migs_dir = tmp_path / "migrations"
    common = [
        "--app",
        "cli_objects_app:APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(migs_dir),
    ]

    rc, out, err = await _invoke(capsys, "objects", "sync", *common, "--json")
    assert rc == 0, err
    sync_data = json.loads(out)
    assert len(sync_data["written"]) == 3

    rc, out, err = await _invoke(capsys, "objects", "sync", *common)
    assert rc == 0, err
    assert "Synced object mirror" in out

    rc, out, err = await _invoke(capsys, "objects", "check", *common, "--json")
    assert rc == 0, err
    assert json.loads(out)["in_sync"] is True

    rc, out, err = await _invoke(capsys, "objects", "check", *common)
    assert rc == 0, err
    assert "Object mirror is in sync." in out

    # Tamper with one mirrored file -> objects check reports drift with exit code 2.
    first_file = Path(sync_data["written"][0])
    await asyncio.to_thread(first_file.write_text, "-- drifted\n", encoding="utf-8")

    rc, out, err = await _invoke(capsys, "objects", "check", *common, "--json")
    assert rc == 2, err
    assert json.loads(out)["in_sync"] is False

    rc, out, err = await _invoke(capsys, "objects", "check", *common)
    assert rc == 2, err
    assert "[MODIFIED]" in out


async def test_cli_scaffold_strip_prefix_and_pg_error_diagnostics(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".legacy_tag (\n'
        "  id SERIAL PRIMARY KEY,\n"
        "  code TEXT NOT NULL UNIQUE,\n"
        "  label TEXT NOT NULL\n"
        ");\n"
        f'CREATE VIEW "{schema}".v_legacy_tag AS '
        f'SELECT id, code, label FROM "{schema}".legacy_tag;',
    )
    out_no_ext = tmp_path / "scaf_mod"
    rc, _, err = await _invoke(
        capsys,
        "adopt",
        "scaffold",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--strip-prefix",
        "legacy_",
        "--out",
        str(out_no_ext),
    )
    assert rc == 0, err
    assert "has no '.py' suffix" in err
    scaf_code = await asyncio.to_thread(out_no_ext.read_text, encoding="utf-8")
    assert "class Tag(" in scaf_code

    # Exercise --strip-prefix with no --schema (defaults to public) and with 2 schemas.
    rc_def, _, err_def = await _invoke(
        capsys,
        "adopt",
        "scaffold",
        "--dsn",
        pg_db.dsn,
        "--pool-mode",
        pg_info.pool_mode,
        "--strip-prefix",
        "legacy_",
    )
    assert rc_def == 0, err_def
    rc_multi, _, err_multi = await _invoke(
        capsys,
        "adopt",
        "scaffold",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--schema",
        "public",
        "--pool-mode",
        pg_info.pool_mode,
        "--strip-prefix",
        "legacy_",
    )
    assert rc_multi == 0, err_multi

    # Drop-blocked 2BP01 error formatting in both `adopt apply` and `sync`.
    app_file = tmp_path / "scaf_err_app.py"
    await asyncio.to_thread(app_file.write_text, scaf_code, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    common = [
        "--app",
        "scaf_err_app:APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]
    # Add a column drop via sync (legacy_tag is unmapped -> DROP TABLE blocked by v_legacy_tag).
    rc_sync, _, err_sync = await _invoke(
        capsys,
        "sync",
        "--title",
        "sync_blocked",
        "--allow-breaking",
        "--allow-destructive",
        *common,
    )
    assert rc_sync == 1
    assert "2BP01" in err_sync

    # Force a 2BP01 inside adopt apply by dropping a view-referenced column (`label`).
    narrowed = scaf_code.replace("    label: pg.Col[str]\n", "")
    narrowed_file = tmp_path / "scaf_err_narrow_app.py"
    await asyncio.to_thread(narrowed_file.write_text, narrowed, encoding="utf-8")
    rc_adopt, _, err_adopt = await _invoke(
        capsys,
        "adopt",
        "apply",
        "--allow-breaking",
        "--allow-destructive",
        "--app",
        "scaf_err_narrow_app:APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    )
    assert rc_adopt == 1
    assert "2BP01" in err_adopt
    assert "v_legacy_tag" in err_adopt


async def test_cli_multischema_and_desc_expr_index_scaffold(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s1 = pg_db.schema
    s2 = f"{pg_db.schema}_extra"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=s2, if_not_exists=True))
    try:
        load_sql_schema(
            pg_db,
            pg_info,
            f'CREATE TABLE "{s1}".notification (\n'
            "  notification_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
            "  high_priority BOOLEAN NOT NULL DEFAULT FALSE,\n"
            "  is_read BOOLEAN NOT NULL DEFAULT FALSE,\n"
            "  score INT NOT NULL DEFAULT 0\n"
            ");\n"
            f'CREATE INDEX ix_notif_prio ON "{s1}".notification '
            "USING btree (((high_priority AND NOT is_read)) DESC, (score + 1) DESC NULLS LAST, "
            "((score) + (1)) ASC NULLS FIRST);\n"
            f'CREATE TABLE "{s2}".audit_entry (\n'
            "  audit_entry_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
            "  notification_id BIGINT NOT NULL REFERENCES "
            f'"{s1}".notification(notification_id)\n'
            ");\n",
        )
        rc_audit, out_audit, err_audit = await _invoke(
            capsys,
            "adopt",
            "audit",
            "--dsn",
            pg_db.dsn,
            "--schema",
            s1,
            "--schema",
            s2,
            "--pool-mode",
            pg_info.pool_mode,
        )
        assert rc_audit == 0, err_audit
        assert "notification" in out_audit
        assert "audit_entry" in out_audit

        rc_scaf, out_scaf, err_scaf = await _invoke(
            capsys,
            "adopt",
            "scaffold",
            "--dsn",
            pg_db.dsn,
            "--schema",
            s1,
            "--schema",
            s2,
            "--pool-mode",
            pg_info.pool_mode,
        )
        assert rc_scaf == 0, err_scaf
        assert "pgm.legacy_index_expr(" in out_scaf
        assert ".desc()" in out_scaf
        assert f"schema={s2!r}" in out_scaf
        assert f"schemas=({s1!r}, {s2!r})" in out_scaf
    finally:
        await pgm.apply_ddl(pg_db, pgm.DropSchema(schema=s2, if_exists=True, cascade=True))


async def test_cli_upgrade_discovers_migrations_from_dir(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_args = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]
    # 1. Empty app.migrations and no migrations/ dir on disk -> applies 0 cleanly
    monkeypatch.chdir(tmp_path)
    rc, out, err = await _invoke(capsys, "migration", "upgrade", *base_args)
    assert rc == 0, err
    assert "Applied 0 migration(s)." in out

    # 2. Explicit missing --dir fails cleanly with MigrationError (exit 1)
    rc, _, err = await _invoke(
        capsys, "migration", "upgrade", "--dir", str(tmp_path / "does_not_exist"), *base_args
    )
    assert rc == 1
    assert "Migrations directory does not exist" in err

    # 3. Render a JSON migration to a custom directory, then upgrade via `--dir`
    custom_dir = tmp_path / "custom_migs"
    rc, out, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "dir_init",
        "--out-dir",
        str(custom_dir),
        *base_args,
    )
    assert rc == 0, err
    assert len(list(custom_dir.glob("*_dir_init.json"))) == 1

    rc, out, err = await _invoke(
        capsys, "migration", "upgrade", "--dir", str(custom_dir), *base_args, "--json"
    )
    assert rc == 0, err
    rows = json.loads(out)
    assert len(rows) == 1
    assert rows[0]["title"] == "dir_init"

    # 4. Rollback then auto-discover from default `migrations/` dir without `--dir`
    rc, out, err = await _invoke(
        capsys, "rollback", "--steps", "1", "--allow-destructive", *base_args
    )
    assert rc == 0, err
    assert "Rolled back 1 migration(s)" in out

    default_dir = tmp_path / "migrations"
    custom_dir.rename(default_dir)
    rc, out, err = await _invoke(capsys, "migration", "upgrade", *base_args)
    assert rc == 0, err
    assert "Applied 1 migration(s)." in out
