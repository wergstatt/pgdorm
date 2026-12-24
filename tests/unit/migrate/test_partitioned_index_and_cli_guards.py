"""Unit tests for partitioned index DDL planning, hazards, and offline CLI render guards."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from pgdorm.migrate._catalog import DdlAction
from pgdorm.migrate._plan import compile_plan

pytestmark = pytest.mark.unit


def test_partitioned_create_index_and_add_unique_compile_contracts() -> None:
    idx = pgdm.IndexSnapshot(name="ix_door_event_badge", columns=("badge_code",))

    online_plan = compile_plan(
        [pgdm.CreateIndex(table="door_event", index=idx, partitioned=True)],
        schema="security",
        online=True,
    )
    assert len(online_plan.steps) == 1
    step = online_plan.steps[0]
    assert step.transactional is False
    assert step.sql is not None
    assert "ON ONLY" in step.sql
    assert isinstance(step.action, DdlAction)
    assert step.action.partitioned_index is not None
    assert step.action.partitioned_index.table == "door_event"
    assert step.action.partitioned_index.schema == "security"
    assert step.action.partitioned_index.index == idx

    offline_plan = compile_plan(
        [pgdm.CreateIndex(table="door_event", index=idx, partitioned=True)],
        schema="security",
        online=False,
    )
    assert len(offline_plan.steps) == 1
    assert isinstance(offline_plan.steps[0].action, DdlAction)
    assert offline_plan.steps[0].action.partitioned_index is None
    assert offline_plan.steps[0].sql is not None
    assert "ON ONLY" not in offline_plan.steps[0].sql
    assert offline_plan.steps[0].hazard_level is pgdm.HazardLevel.LOCK_SENSITIVE
    assert offline_plan.steps[0].lock_mode is pgdm.LockMode.SHARE

    uq_plan = compile_plan(
        [
            pgdm.AddUnique(
                table="door_event",
                unique=pgdm.UniqueSnapshot(
                    name="uq_door_event_badge_scan",
                    columns=("badge_code", "scanned_at"),
                ),
                transactional_only=True,
            )
        ],
        schema="security",
        online=True,
    )
    assert any(h.level is pgdm.HazardLevel.LOCK_SENSITIVE for h in uq_plan.hazards)


async def test_cli_migration_render_no_rename_and_allow_empty_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Empty offline diff skips writing a file unless --allow-empty is passed.
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    app_mod = tmp_path / "render_app.py"
    app_mod.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n"
        "APP = pgdm.MigrationApp(\n"
        "    schemas=('core',),\n"
        "    tables=(Region,),\n"
        "    migrations=(\n"
        "        pgdm.Migration(\n"
        "            version='20260101_aaaaaa',\n"
        "            title='init',\n"
        "            ops=(pgdm.CreateTable(\n"
        "                table=pgdm.snapshot_from_tables(Region, schema='core').tables['region']\n"
        "            ),),\n"
        "        ),\n"
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )

    import sys

    sys.path.insert(0, str(tmp_path))
    try:
        rc_skip = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--app",
                "render_app:APP",
                "--title",
                "noop_change",
                "--offline",
                "--dir",
                str(mig_dir),
            ]
        )
        assert rc_skip == 0
        assert list(mig_dir.glob("*.py")) == []
        out_skip = capsys.readouterr().out
        assert "No schema changes" in out_skip or "allow-empty" in out_skip

        rc_empty = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--app",
                "render_app:APP",
                "--title",
                "explicit_empty",
                "--offline",
                "--allow-empty",
                "--dir",
                str(mig_dir),
            ]
        )
        assert rc_empty == 0
        written = list(mig_dir.glob("*_explicit_empty.py"))
        assert len(written) == 1

        # 2. Potential rename blocks by default and proceeds cleanly with --no-rename.
        rename_mod = tmp_path / "rename_app.py"
        rename_mod.write_text(
            "from dataclasses import replace\n"
            "import pgdorm.migrate as pgdm\n"
            "from tests.test_support.dorm import Region\n"
            "base = pgdm.snapshot_from_tables(Region, schema='core').tables['region']\n"
            "renamed_cols = tuple(\n"
            "    pgdm.ColumnSnapshot(name='label', pg_type=c.pg_type, nullable=c.nullable)\n"
            "    if c.name == 'name' else c\n"
            "    for c in base.columns\n"
            ")\n"
            "old_tbl = replace(base, columns=renamed_cols)\n"
            "APP = pgdm.MigrationApp(\n"
            "    schemas=('core',),\n"
            "    tables=(Region,),\n"
            "    migrations=(pgdm.Migration(\n"
            "        version='20260101_aaaaaa',\n"
            "        title='init',\n"
            "        ops=(pgdm.CreateTable(table=old_tbl),),\n"
            "    ),),\n"
            ")\n",
            encoding="utf-8",
        )

        rc_blocked = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--app",
                "rename_app:APP",
                "--title",
                "drop_add_col",
                "--offline",
            ]
        )
        assert rc_blocked != 0
        err_blocked = capsys.readouterr().err
        assert "--no-rename" in err_blocked

        rc_allowed = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--app",
                "rename_app:APP",
                "--title",
                "drop_add_col",
                "--offline",
                "--no-rename",
            ]
        )
        assert rc_allowed == 0
        out_allowed = capsys.readouterr().out
        assert "DropColumn" in out_allowed
        assert "AddColumn" in out_allowed
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("render_app", None)
        sys.modules.pop("rename_app", None)
