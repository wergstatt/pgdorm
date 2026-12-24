"""Unit tests for offline `render --from-empty` and `UpgradeDryRunPlan` models."""

import ast
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._exec as pgm_exec
from tests.test_support.dorm import Region

pytestmark = pytest.mark.unit


async def _noop_backfill(_tx: pgd.Transaction) -> None:
    return None


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_render_from_empty_offline_stdout_and_out_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app_mod = tmp_path / "offline_dorm_app.py"
    app_mod.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Dormitory, Region\n\n"
        'APP = pgdm.MigrationApp(pgd.Registry(Region, Dormitory), schema="core")\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    rc, out, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "initial_schema",
        "--app",
        "offline_dorm_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc == 0, err
    assert "pgdm.Migration(" in out
    assert 'title="initial_schema"' in out
    assert 'pgdm.CreateSchema(schema="core"' in out
    assert "pgdm.CreateTable(" in out
    # Offline render omits snapshot hashes to avoid false DriftError without PG canonicalization.
    assert "before_snapshot_hash" not in out
    assert "after_snapshot_hash" not in out
    ast.parse(out)

    out_dir = tmp_path / "migrations"
    rc_dir, out_dir_msg, err_dir = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "initial_schema",
        "--dir",
        str(out_dir),
        "--app",
        "offline_dorm_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_dir == 0, err_dir
    assert "Wrote " in out_dir_msg
    files = list(out_dir.glob("*_initial_schema.py"))
    assert len(files) == 1
    ast.parse(files[0].read_text(encoding="utf-8"))


async def test_render_from_empty_offline_rejects_cross_boundary_fk(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # Booking in `desk` references Dormitory in `core`; managing only `desk` fails FK closure.
    bad_mod = tmp_path / "bad_closure_app.py"
    bad_mod.write_text(
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Booking, Guest\n\n"
        'APP = pgdm.MigrationApp(tables=(Guest, Booking), schemas=("desk",), schema="desk")\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "broken_closure",
        "--app",
        "bad_closure_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc == 1
    assert "MigrationError:" in err


def test_upgrade_dry_run_plan_properties() -> None:
    empty_dry = pgm_exec.UpgradeDryRunPlan(schema="core", migrations=())
    assert empty_dry.is_empty
    assert empty_dry.total_steps == 0
    assert empty_dry.hazards == ()

    ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreateSchema(schema="core", if_not_exists=True),
        pgdm.CreateTable(
            table=pgdm.snapshot_from_tables(Region, schema="core").tables["region"],
        ),
        pgdm.RunPython(name="seed_regions", fn=_noop_backfill),
        pgdm.DropColumn(table="region", column="name"),
    )
    plan = pgdm.compile_plan(ops, schema="core", version="20261201_aaaaaa", title="mixed_step")
    mig = pgdm.Migration(version="20261201_aaaaaa", title="mixed_step", ops=ops)
    groups = tuple(
        pgm_exec.UpgradeStepGroup(transactional=is_tx, steps=tuple(s for _, s in grp))
        for is_tx, grp in pgm_exec._group_steps(plan.steps)
    )
    dry = pgm_exec.UpgradeDryRunPlan(
        schema="core",
        migrations=(pgm_exec.PlannedMigrationUpgrade(migration=mig, plan=plan, groups=groups),),
    )
    assert not dry.is_empty
    assert dry.total_steps == len(plan.steps)
    assert dry.hazards == plan.hazards
