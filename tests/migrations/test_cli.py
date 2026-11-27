import json
import subprocess
import sys
from pathlib import Path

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


async def test_cli_end_to_end_with_pyproject_tomllib(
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

    # 3. Sync via CLI (writes to fixed `_pgdorm` schema)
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

    # 5. Out-of-band DDL -> `drift` exits with code 2!
    await pg_db.execute_raw(f'ALTER TABLE "{pg_db.schema}"."account" ADD COLUMN cli_rogue TEXT')
    res_drift_bad = _run_cli(*common, "--json", "drift")
    assert res_drift_bad.returncode == 2
    assert json.loads(res_drift_bad.stdout)["in_sync"] is False
