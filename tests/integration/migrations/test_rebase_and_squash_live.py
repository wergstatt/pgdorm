"""Live PostgreSQL tests for `migration rebase` and `migration squash` CLI workflows."""

import json
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_cli_rebase_and_squash_online_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert pg_db.schema is not None
    migs_dir = tmp_path / "migs"
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(migs_dir),
    ]

    # 1. Online rebase when DB has 0 applied migrations reports clean no-op (text & json)
    migs_dir.mkdir()
    rc, out, err = await _invoke(capsys, "migration", "rebase", *common)
    assert rc == 0, err
    assert "No applied migrations" in out
    rc, out_j, err = await _invoke(capsys, "migration", "rebase", *common, "--json")
    assert rc == 0, err
    assert json.loads(out_j)["after_version"] is None

    # 2. Render initial migration + apply it on PG
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "init_schema",
        *common,
    )
    assert rc == 0, err
    init_mig = pgdm.discover_migrations(migs_dir)[0]
    rc, _, err = await _invoke(capsys, "migration", "upgrade", *common)
    assert rc == 0, err

    # 3. Simulate a stale feature-branch migration that sorts BEFORE the already-applied init_mig
    stale_path = migs_dir / "20200101_aaaaaa_feature_col.py"
    stale_path.write_text(
        "# Feature branch migration comment\n"
        "import pgdorm.migrate as pgdm\n\n"
        "M_20200101_AAAAAA_FEATURE_COL = pgdm.Migration(\n"
        "    version='20200101_aaaaaa',\n"
        "    title='feature_col',\n"
        "    ops=(\n"
        "        pgdm.AddColumn(\n"
        "            table='account',\n"
        "            column=pgdm.ColumnSnapshot(\n"
        "                name='branch_tag', pg_type='text', nullable=True\n"
        "            ),\n"
        "        ),\n"
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )

    # Online rebase refuses explicit already-applied target
    rc_refuse, _, err_refuse = await _invoke(
        capsys, "migration", "rebase", "--rev", init_mig.version, *common
    )
    assert rc_refuse == 1
    assert "already-applied" in err_refuse

    # Online rebase auto-detects stale unapplied migration and rewrites it past init_mig
    rc, out_reb, err = await _invoke(capsys, "migration", "rebase", *common)
    assert rc == 0, err
    assert "Rebased 20200101_aaaaaa ->" in out_reb
    assert not stale_path.exists()

    # Rebased migration now applies cleanly via `migration upgrade`!
    rc, _, err = await _invoke(capsys, "migration", "upgrade", *common)
    assert rc == 0, err
    migs_after_reb = pgdm.discover_migrations(migs_dir)
    assert len(migs_after_reb) == 2

    # 4. Online `migration squash --through <tip>` refuses live-applied VERSIONED without --force
    rc_guard, _, err_guard = await _invoke(
        capsys, "migration", "squash", "--through", migs_after_reb[-1].version, *common
    )
    assert rc_guard == 1
    assert "live-applied VERSIONED" in err_guard

    # Online squash with --dsn and WITHOUT --app runs live-applied guard + concatenation
    no_app_dir = tmp_path / "no_app_migs"
    no_app_dir.mkdir()
    for p in migs_dir.glob("*.py"):
        (no_app_dir / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    rc_noapp, out_noapp, err_noapp = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        migs_after_reb[-1].version,
        "--force",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(no_app_dir),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_noapp == 0, err_noapp
    assert "concatenated" in out_noapp

    # With `--force` + `--app` + `--dsn`, squashes via PG-canonicalized model-diff!
    rc_sq, out_sq, err_sq = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        migs_after_reb[-1].version,
        "--title",
        "squashed_v1",
        "--force",
        *common,
    )
    assert rc_sq == 0, err_sq
    assert "model-diff" in out_sq
    squashed = pgdm.discover_migrations(migs_dir)
    assert len(squashed) == 1
    assert squashed[0].version == migs_after_reb[-1].version
    assert squashed[0].after_snapshot_hash is not None
