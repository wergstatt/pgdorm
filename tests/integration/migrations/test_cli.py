import json
import subprocess
import sys
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_cli_end_to_end_and_full_audit_trail(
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
        pg_info.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # 1. Dry-run plan (--json and human-readable)
    rc, out, err = await _invoke(capsys, *common, "--json", "plan")
    assert rc == 0, err
    plan_data = json.loads(out)
    assert len(plan_data["steps"]) > 0

    rc, out, err = await _invoke(capsys, *common, "plan")
    assert rc == 0, err
    assert "[1]" in out

    # 2. Render self-contained Python Migration value
    rc, out, err = await _invoke(
        capsys, *common, "render", "--version", "0001", "--name", "cli_init"
    )
    assert rc == 0, err
    assert "M_0001_CLI_INIT = pgm.Migration(" in out

    # 3. Sync via CLI in human-readable mode first on a second check, plus JSON sync
    rc, out, err = await _invoke(capsys, *common, "--json", "sync", "--name", "cli_init")
    assert rc == 0, err
    assert json.loads(out)["status"] == "APPLIED"

    # Re-running sync and plan on an up-to-date schema reports no-op cleanly
    rc, out, err = await _invoke(capsys, *common, "sync")
    assert rc == 0, err
    assert "Already up to date." in out

    rc, out, err = await _invoke(capsys, *common, "plan")
    assert rc == 0, err
    assert "0 steps" in out

    # 4. Status + History + Drift (both JSON and human-readable)
    rc, out, err = await _invoke(capsys, *common, "--json", "status")
    assert rc == 0, err
    status_data = json.loads(out)
    assert status_data["ledger_schema"] == "_pgdorm"
    assert status_data["in_sync"] is True
    assert status_data["pending_ops"] == 0

    rc, out, err = await _invoke(capsys, *common, "status")
    assert rc == 0, err
    assert "drift=clean" in out

    rc, out, err = await _invoke(capsys, *common, "--json", "history")
    assert rc == 0, err
    assert len(json.loads(out)) == 1

    rc, out, err = await _invoke(capsys, *common, "history")
    assert rc == 0, err
    assert "cli_init" in out

    rc, out, err = await _invoke(capsys, *common, "drift")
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
        version="tmp",
        name="tmp",
        schema=pg_db.schema,
        online=True,
    )
    await pgm.execute_step(pg_db, unval_plan.steps[0])
    rc, out, err = await _invoke(capsys, *common, "--json", "drift")
    assert rc == 2
    assert json.loads(out)["in_sync"] is False

    rc, out, err = await _invoke(capsys, *common, "drift")
    assert rc == 2
    assert "Drift detected" in out
    assert "unvalidated_constraint" in out

    rc, out, err = await _invoke(capsys, *common, "sync")
    assert rc == 1
    assert "MigrationError:" in err

    # 6. Verify FULL DB-encoded CLI audit log via `pgdorm audit` (JSON + text) AND ORM!
    rc, out, err = await _invoke(capsys, *common, "--json", "audit")
    assert rc == 0, err
    audit_rows = json.loads(out)
    assert [r["command"] for r in audit_rows] == [
        "plan",
        "plan",
        "render",
        "sync",
        "sync",
        "plan",
        "status",
        "status",
        "history",
        "history",
        "drift",
        "drift",
        "drift",
        "sync",
    ]
    assert audit_rows[-3]["outcome"] == "drifted"
    assert audit_rows[-2]["outcome"] == "drifted"
    assert audit_rows[-1]["outcome"] == "blocked"
    assert [r["exit_code"] for r in audit_rows[-3:]] == [2, 2, 1]

    # Credentials in `--dsn` MUST be redacted everywhere in the DB audit log!
    for row in audit_rows:
        assert pg_info.password not in json.dumps(row["argv"])
        assert "<redacted>" in row["argv"]

    rc, out, err = await _invoke(capsys, *common, "audit")
    assert rc == 0, err
    assert "SYNC" in out and "DRIFTED" in out

    # Verify typed ORM query & junction link from `cli_invocation` -> `migration`!
    orm_audit = await pgm.cli_audit_log(pg_db)
    assert len(orm_audit) == 14
    assert all(isinstance(r, pgm.CliInvocationRecord) for r in orm_audit)
    assert orm_audit[3].cli_command_id is pgm.CliCommandEnum.SYNC
    assert orm_audit[3].cli_outcome_id is pgm.CliOutcomeEnum.SUCCEEDED

    linked = await pg_db.all(
        pg.select(pgm.CliInvocationMigration)
        .columns(
            pgm.CliInvocationRecord.cli_command_id,
            pgm.MigrationRecord.version,
            pgm.MigrationRecord.migration_status_id,
        )
        .join(pgm.CliInvocationRecord)
        .join(pgm.MigrationRecord)
        .where(pgm.CliInvocationRecord.target_schema == pg_db.schema)
    )
    assert len(linked) == 1
    assert linked[0][0] == pgm.CliCommandEnum.SYNC
    assert linked[0][2] == pgm.MigrationStatusEnum.APPLIED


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
    rc, _, err = await _invoke(capsys, "--config", str(empty_cfg), "status")
    assert rc == 1
    assert "no app configured" in err

    rc, _, err = await _invoke(
        capsys,
        "--config",
        str(tmp_path / "missing.toml"),
        "--app",
        "tests.integration.migrations.schema:CLI_MIGRATION_APP",
        "status",
    )
    assert rc == 1
    assert "no DSN configured" in err

    # Invalid app targets fail loudly
    with pytest.raises(ValueError, match=r"module\.path:attr"):
        await pgm.run_cli(["--app", "not_a_target", "--dsn", pg_info.dsn, "status"])
    with pytest.raises(TypeError, match="MigrationApp"):
        await pgm.run_cli(
            ["--app", "tests.integration.migrations.schema:Account", "--dsn", pg_info.dsn, "status"]
        )

    # Adopt existing schema with `baseline`, then apply code-defined migration via `upgrade`
    from tests.integration.migrations.schema import Account, Order, OrderStatusType

    await pg_db.create_all(OrderStatusType, Account, Order)
    base_args = [
        "--app",
        "tests.integration.migrations.schema:CLI_MIGRATION_APP",
        f"--dsn={pg_info.dsn}",
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]
    rc, out, err = await _invoke(capsys, *base_args, "--json", "baseline", "--version", "0000_base")
    assert rc == 0, err
    assert json.loads(out)["version"] == "0000_base"

    # Duplicate baseline fails cleanly as MigrationError (outcome=FAILED)
    rc, _, err = await _invoke(capsys, *base_args, "baseline", "--version", "0000_base")
    assert rc == 1
    assert "MigrationError:" in err

    rc, out, err = await _invoke(capsys, *base_args, "--json", "upgrade")
    assert rc == 0, err
    applied = json.loads(out)
    assert len(applied) == 1
    assert applied[0]["version"] == "0001"

    # Re-running upgrade in human-readable mode applies 0 migrations
    rc, out, err = await _invoke(capsys, *base_args, "upgrade")
    assert rc == 0, err
    assert "Applied 0 migration(s)." in out

    # Human-readable `plan` with hazards, human-readable `sync` blocked by UnsafeMigrationError,
    # and human-readable `sync` applying with `--allow-destructive`
    rc, out, err = await _invoke(capsys, *base_args, "plan")
    assert rc == 0, err
    assert "HAZARD [" in out

    rc, _, err = await _invoke(capsys, *base_args, "sync", "--allow-drift")
    assert rc == 1
    assert "MigrationError:" in err

    rc, out, err = await _invoke(capsys, *base_args, "sync", "--allow-drift", "--allow-destructive")
    assert rc == 0, err
    assert "Synced " in out

    # Also verify human-readable `baseline` output on an isolated sibling schema
    base_schema = f"{pg_db.schema}_cli_base"
    await pgm.apply_ddl(pg_db, pgm.create_schema(base_schema, if_not_exists=True))
    try:
        rc, out, err = await _invoke(
            capsys,
            "--app",
            "tests.integration.migrations.schema:CLI_MIGRATION_APP",
            "--dsn",
            pg_info.dsn,
            "--schema",
            base_schema,
            "--pool-mode",
            pg_info.pool_mode,
            "baseline",
            "--version",
            "0000_text",
        )
        assert rc == 0, err
        assert "Baselined" in out
    finally:
        await pgm.apply_ddl(pg_db, pgm.drop_schema(base_schema, if_exists=True, cascade=True))

    # Verify `--dsn=...` equals-form redaction in audit trail
    entries = await pgm.cli_audit_log(pg_db)
    assert any("--dsn=<redacted>" in e.argv_json for e in entries)
    assert all(pg_info.password not in json.dumps(e.argv_json) for e in entries)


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
    assert "audit" in res.stdout
