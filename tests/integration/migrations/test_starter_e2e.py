import shutil
import sys
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm

STARTER_DIR = Path(__file__).resolve().parents[3] / "starter"


@pytest.mark.integration
async def test_starter_project_cli_end_to_end(
    pg_db: pg.Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy `starter/`, render initial migration offline, upgrade live PG, verify 0 drift."""
    work = tmp_path / "starter_copy"
    shutil.copytree(STARTER_DIR, work)
    monkeypatch.syspath_prepend(str(work))
    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    migs_dir = work / "dorm" / "migrations"
    assert (
        await pgm.run_cli(
            [
                "--app",
                "dorm.db:APP",
                "render",
                "--offline",
                "--title",
                "initial_schema",
                "--out-dir",
                str(migs_dir),
            ]
        )
        == 0
    )

    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    import importlib

    db_mod = importlib.import_module("dorm.db")
    app: pgm.MigrationApp = db_mod.APP
    assert len(app.migrations) == 1
    await pgm.upgrade_schema(pg_db, app.migrations, tables=app.tables)
    report = await pgm.check_drift(pg_db, tables=app.tables)
    assert report.in_sync
