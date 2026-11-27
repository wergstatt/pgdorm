import json
import subprocess
import sys
from pathlib import Path

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pgdorm.migrate", *args],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


async def test_cli_end_to_end_and_full_audit_trail(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "pyproject.toml"
    cfg.write_text(
        '[tool.pgdorm]\napp = "tests.migrations.schema:CLI_APP"\n',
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

    # 1. Dry-run plan (--json)
    res_plan = _run_cli(*common, "--json", "plan")
    assert res_plan.returncode == 0, res_plan.stderr
    plan_data = json.loads(res_plan.stdout)
    assert len(plan_data["steps"]) > 0

    # 2. Render self-contained Python Migration value
    res_render = _run_cli(*common, "render", "--version", "0001", "--name", "cli_init")
    assert res_render.returncode == 0, res_render.stderr
    assert "M_0001_CLI_INIT = pg.Migration(" in res_render.stdout

    # 3. Sync via CLI (writes to fixed `_pgdorm` schema + links CliInvocationMigration)
    res_sync = _run_cli(*common, "--json", "sync", "--name", "cli_init")
    assert res_sync.returncode == 0, res_sync.stderr
    sync_data = json.loads(res_sync.stdout)
    assert sync_data["status"] == "APPLIED"

    # 4. Status + History + Drift (exit 0 when clean)
    res_status = _run_cli(*common, "--json", "status")
    assert res_status.returncode == 0, res_status.stderr
    status_data = json.loads(res_status.stdout)
    assert status_data["ledger_schema"] == "_pgdorm"
    assert status_data["in_sync"] is True
    assert status_data["pending_ops"] == 0

    res_hist = _run_cli(*common, "--json", "history")
    assert res_hist.returncode == 0, res_hist.stderr
    assert len(json.loads(res_hist.stdout)) == 1

    res_drift_ok = _run_cli(*common, "drift")
    assert res_drift_ok.returncode == 0

    # 5. Out-of-band DDL -> `drift` exits with code 2 (outcome=DRIFTED), `sync` blocked (BLOCKED)!
    rogue_plan = pg.compile_plan(
        [
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="cli_rogue", pg_type="text", nullable=True),
            )
        ],
        schema=pg_db.schema,
    )
    assert rogue_plan.steps[0].sql is not None
    await pg_db._execute_ddl(rogue_plan.steps[0].sql)
    res_drift_bad = _run_cli(*common, "--json", "drift")
    assert res_drift_bad.returncode == 2
    assert json.loads(res_drift_bad.stdout)["in_sync"] is False

    res_sync_blocked = _run_cli(*common, "sync")
    assert res_sync_blocked.returncode == 1

    # 6. Verify FULL DB-encoded CLI audit log via `pgdorm audit --json` AND typed ORM queries!
    res_audit = _run_cli(*common, "--json", "audit")
    assert res_audit.returncode == 0, res_audit.stderr
    audit_rows = json.loads(res_audit.stdout)
    assert [r["command"] for r in audit_rows] == [
        "plan",
        "render",
        "sync",
        "status",
        "history",
        "drift",
        "drift",
        "sync",
    ]
    assert [r["outcome"] for r in audit_rows] == [
        "succeeded",
        "succeeded",
        "succeeded",
        "succeeded",
        "succeeded",
        "succeeded",
        "drifted",
        "blocked",
    ]
    assert [r["exit_code"] for r in audit_rows] == [0, 0, 0, 0, 0, 0, 2, 1]

    # Credentials in `--dsn` MUST be redacted everywhere in the DB audit log!
    for row in audit_rows:
        assert pg_info.password not in json.dumps(row["argv"])
        assert "<redacted>" in row["argv"]

    # Verify typed ORM query & junction link from `cli_invocation` -> `migration`!
    orm_audit = await pg.cli_audit_log(pg_db)
    assert len(orm_audit) == 8
    assert all(isinstance(r, pg.CliInvocationRecord) for r in orm_audit)
    assert orm_audit[2].cli_command_id is pg.CliCommandEnum.SYNC
    assert orm_audit[2].cli_outcome_id is pg.CliOutcomeEnum.SUCCEEDED
    assert orm_audit[6].cli_outcome_id is pg.CliOutcomeEnum.DRIFTED
    assert orm_audit[7].cli_outcome_id is pg.CliOutcomeEnum.BLOCKED

    linked = await pg_db.all(
        pg.select(pg.CliInvocationMigration)
        .columns(
            pg.CliInvocationRecord.cli_command_id,
            pg.MigrationRecord.version,
            pg.MigrationRecord.migration_status_id,
        )
        .join(pg.CliInvocationRecord)
        .join(pg.MigrationRecord)
        .where(pg.CliInvocationRecord.target_schema == pg_db.schema)
    )
    assert len(linked) == 1
    assert linked[0][0] == pg.CliCommandEnum.SYNC
    assert linked[0][2] == pg.MigrationStatusEnum.APPLIED
