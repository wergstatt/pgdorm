import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB

REPO_ROOT = Path(__file__).resolve().parents[3]
STARTER_DIR = REPO_ROOT / "starter"


@pytest.mark.integration
async def test_starter_project_cli_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Copy `starter/`, render initial migration against live PG, upgrade, verify 0 drift."""
    assert pg_db.schema is not None
    work = tmp_path / "starter_copy"
    shutil.copytree(STARTER_DIR, work)
    monkeypatch.syspath_prepend(str(work))
    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    # Render initial migration without --dir; defaults to app.migrations_dir (dorm/migrations)
    migs_dir = work / "dorm" / "migrations"
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "initial_schema",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
    assert "Wrote " in capsys.readouterr().out
    assert len(list(migs_dir.glob("*_initial_schema.py"))) == 1

    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    import importlib

    db_mod = importlib.import_module("dorm.db")
    app: pgdm.MigrationApp = db_mod.APP
    assert len(app.migrations) == 1
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "upgrade",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
    upgrade_out = capsys.readouterr().out
    assert "Applied 1 migration(s)." in upgrade_out
    assert "Hint:" not in upgrade_out
    report = await pgdm.check_drift(pg_db, schema=pg_db.schema, tables=app.tables)
    assert report.in_sync

    # Online render on an already-synced DB skips writing unless --allow-empty is passed.
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "noop_online",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
    assert "No schema changes detected" in capsys.readouterr().out
    assert list(migs_dir.glob("*_noop_online.py")) == []

    empty_out_dir = tmp_path / "empty_online_out"
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "empty_allowed",
                "--allow-empty",
                "--dir",
                str(empty_out_dir),
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
    assert "Wrote " in capsys.readouterr().out
    assert len(list(empty_out_dir.glob("*_empty_allowed.py"))) == 1

    # Live render with an unmatched --rename flag fails fast instead of silently dropping typos.
    with pytest.raises(ValueError, match=r"matched no Drop/Add pair.*guest\.phone=contact_phone"):
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_unmatched",
                "--rename",
                "guest.phone=contact_phone",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_info.dsn,
                "--schema",
                pg_db.schema,
            ]
        )

    # Live render with --stdout previews the RenameColumn migration without writing to disk.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RenameColumn(table="region", old_name="name", new_name="legacy_name"),
        schema=pg_db.schema,
    )
    capsys.readouterr()
    assert (
        await pgdm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_matched",
                "--rename",
                "region.legacy_name=name",
                "--stdout",
                "--app",
                "dorm.db:APP",
                "--dsn",
                pg_db.dsn,
                "--schema",
                pg_db.schema,
            ]
        )
        == 0
    )
    rendered_rename = capsys.readouterr().out
    assert "pgdm.RenameColumn(" in rendered_rename
    assert 'old_name="legacy_name"' in rendered_rename
    assert 'new_name="name"' in rendered_rename
    assert list(migs_dir.glob("*_live_rename_matched.py")) == []


def _run_project_pytest(project_dir: Path, pg_dsn: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "PYTEST_"))}
    env["PGDORM_TEST_DSN"] = pg_dsn
    py_paths = [str(project_dir), str(REPO_ROOT / "python")]
    if existing := env.get("PYTHONPATH"):
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=project_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.integration
def test_starter_pytest_suite_runs_against_live_pg(
    pg_info: PgContainerInfo, tmp_path: Path
) -> None:
    """Execute `starter/tests/` directly with pytest against live PostgreSQL."""
    work = tmp_path / "starter_pytest"
    shutil.copytree(STARTER_DIR, work)
    proc = _run_project_pytest(work, pg_info.admin_dsn or pg_info.dsn)
    assert proc.returncode == 0, f"starter pytest failed:\n{proc.stdout}\n{proc.stderr}"
    assert "1 passed" in proc.stdout


@pytest.mark.integration
async def test_pgdorm_init_generated_project_pytest_passes(
    pg_info: PgContainerInfo, tmp_path: Path
) -> None:
    """Run `pgdorm init` in an empty directory and execute pytest in the generated project."""
    proj = tmp_path / "fresh_init"
    proj.mkdir()
    assert await pgdm.run_cli(["init", "--package", "savanna", "--project-dir", str(proj)]) == 0
    proc = _run_project_pytest(proj, pg_info.admin_dsn or pg_info.dsn)
    assert proc.returncode == 0, f"pgdorm init pytest failed:\n{proc.stdout}\n{proc.stderr}"
    assert "1 passed" in proc.stdout
