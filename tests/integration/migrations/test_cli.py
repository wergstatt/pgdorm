import json
import subprocess
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
import pgdorm.migrate._plan as pgm_plan
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.migrations.schema import Account, Order, OrderStatusType
from tests.test_support.onboarding import load_sql_schema

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_cli_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert pg_db.schema is not None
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

    # 2. Render tamper-sealed Python migrations (stdout and --out-dir)
    rc, out, err = await _invoke(capsys, "migration", "render", "--title", "cli_init", *common)
    assert rc == 0, err
    assert "_CLI_INIT = pgdm.Migration(" in out
    assert 'title="cli_init"' in out
    assert "after_snapshot_hash=" in out

    out_dir = tmp_path / "rendered_migs"
    rc, out, err = await _invoke(
        capsys, "migration", "render", "--title", "cli_init", "--dir", str(out_dir), *common
    )
    assert rc == 0, err
    written = list(out_dir.glob("*_cli_init.py"))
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
    assert status_data["ledger_schema"] == "_pgdm"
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
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table="account",
            column=pgdm.ColumnSnapshot(name="cli_rogue", pg_type="text", nullable=True),
        ),
    )
    unval_plan = pgdm.compile_plan(
        (
            pgdm.AddCheck(
                table="account",
                check=pgdm.CheckSnapshot(name="chk_cli_unval", expr_sql="length(email) > 0"),
            ),
        ),
        title="tmp",
        schema=pg_db.schema,
        online=True,
    )
    await pgdm.execute_step(pg_db, unval_plan.steps[0])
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
    assert pg_db.schema is not None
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
        await pgdm.run_cli(["status", "--app", "not_a_target", "--dsn", pg_db.dsn])
    with pytest.raises(TypeError, match="MigrationApp"):
        await pgdm.run_cli(
            ["status", "--app", "tests.integration.migrations.schema:Account", "--dsn", pg_db.dsn]
        )

    # Baseline existing schema with `baseline`, then apply migration via `migration upgrade`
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
    base_app_file = tmp_path / "base_only_app.py"
    base_app_file.write_text(
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import CLI_MIGRATION_APP\n"
        f"APP = pgdm.MigrationApp(schemas=({base_schema!r},), "
        "migrations=CLI_MIGRATION_APP.migrations)\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema=base_schema, if_not_exists=True))
    try:
        rc, out, err = await _invoke(
            capsys,
            "baseline",
            "--title",
            "cli_text",
            "--as-of",
            "20990101_aaaaaa",
            "--app",
            "base_only_app:APP",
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
        sys.path.remove(str(tmp_path))
        sys.modules.pop("base_only_app", None)
        await pgdm.apply_ddl(
            pg_db, pgdm.DropSchema(schema=base_schema, if_exists=True, cascade=True)
        )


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
    assert "migration" in res.stdout


async def test_cli_sync_reports_2bp01_error_diagnostics(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert pg_db.schema is not None
    schema = pg_db.schema
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".legacy_tag (\n'
        "  legacy_tag_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
        "  label TEXT NOT NULL\n"
        ");\n"
        f'CREATE VIEW "{schema}".v_legacy_tag AS '
        f'SELECT legacy_tag_id, label FROM "{schema}".legacy_tag;',
    )
    app_file = tmp_path / "sync_err_app.py"
    app_file.write_text(
        f"import pgdorm.migrate as pgdm\n"
        f"APP = pgdm.MigrationApp(schemas=({schema!r},), tables=())\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    rc_sync, _, err_sync = await _invoke(
        capsys,
        "sync",
        "--title",
        "sync_blocked",
        "--allow-breaking",
        "--allow-destructive",
        "--app",
        "sync_err_app:APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    )
    assert rc_sync == 1
    assert "2BP01" in err_sync


async def test_cli_upgrade_discovers_migrations_from_dir(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert pg_db.schema is not None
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

    # 3. Render a Python migration to a custom directory, then upgrade via `--dir`
    custom_dir = tmp_path / "custom_migs"
    rc, out, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "dir_init",
        "--dir",
        str(custom_dir),
        *base_args,
    )
    assert rc == 0, err
    assert len(list(custom_dir.glob("*_dir_init.py"))) == 1

    rc, out, err = await _invoke(
        capsys, "migration", "upgrade", "--dir", str(custom_dir), *base_args, "--json"
    )
    assert rc == 0, err
    rows = json.loads(out)
    assert len(rows) == 1
    assert rows[0]["title"] == "dir_init"

    # 4. Reset tables + ledger then auto-discover from default `migrations/` dir without `--dir`
    await pg_db.drop_schema("_pgdm", cascade=True)
    await pg_db.drop_all(Order, Account, OrderStatusType)

    default_dir = tmp_path / "migrations"
    custom_dir.rename(default_dir)
    rc, out, err = await _invoke(capsys, "migration", "upgrade", *base_args)
    assert rc == 0, err
    assert "Applied 1 migration(s)." in out
