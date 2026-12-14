import shutil
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB

STARTER_DIR = Path(__file__).resolve().parents[3] / "starter"


@pytest.mark.integration
async def test_starter_project_cli_end_to_end(
    pg_db: TestDB, pg_info: PgContainerInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy `starter/`, render initial migration against live PG, upgrade, verify 0 drift."""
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
                "migration",
                "render",
                "--title",
                "initial_schema",
                "--out-dir",
                str(migs_dir),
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

    for mod in list(sys.modules):
        if mod == "dorm" or mod.startswith("dorm."):
            sys.modules.pop(mod, None)

    import importlib

    db_mod = importlib.import_module("dorm.db")
    app: pgm.MigrationApp = db_mod.APP
    assert len(app.migrations) == 1
    await pgm.upgrade_schema(pg_db, app.migrations, schema=pg_db.schema, tables=app.tables)
    report = await pgm.check_drift(pg_db, schema=pg_db.schema, tables=app.tables)
    assert report.in_sync

    # Live render with --rename flag (no-op rename when already in sync) exercises live rename path.
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--title",
                "live_rename_noop",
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
        == 0
    )
