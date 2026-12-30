"""Unit tests for render hazard reporting, package discovery dir, and rename collisions."""

import importlib
import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from pgdorm.runtime import Pool

_cli_format = importlib.import_module("pgdorm.migrate._cli._format")
_cli_online = importlib.import_module("pgdorm.migrate._cli._online")
_cli_types = importlib.import_module("pgdorm.migrate._cli._types")
_plan_mod = importlib.import_module("pgdorm.migrate._plan")


def _make_table_snap(
    name: str, *, cols: tuple[pgdm.ColumnSnapshot, ...] = ()
) -> pgdm.TableSnapshot:
    pk = pgdm.ColumnSnapshot(name=f"{name}_id", pg_type="bigint", nullable=False, primary_key=True)
    return pgdm.TableSnapshot(
        name=name,
        schema="public",
        columns=(pk, *cols),
        primary_key_columns=(f"{name}_id",),
    )


def test_discover_migrations_package_preserves_migrations_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_dir = tmp_path / "sample_migs_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "20260101_aaaaaa_init.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "MIGRATION = pgdm.Migration(version='20260101_aaaaaa', title='init', ops=())\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    try:
        migs = pgdm.discover_migrations(package="sample_migs_pkg")
        assert isinstance(migs, tuple)
        assert len(migs) == 1
        app = pgdm.MigrationApp(schema="public", migrations=migs)
        assert app.migrations_dir == pkg_dir

        override = tmp_path / "explicit_dir"
        app_explicit = pgdm.MigrationApp(schema="public", migrations=migs, migrations_dir=override)
        assert app_explicit.migrations_dir == override

        dir_migs = pgdm.discover_migrations(pkg_dir)
        app_from_dir = pgdm.MigrationApp(schema="public", migrations=dir_migs)
        assert app_from_dir.migrations_dir == pkg_dir
    finally:
        for key in list(sys.modules):
            if key == "sample_migs_pkg" or key.startswith("sample_migs_pkg."):
                sys.modules.pop(key, None)


def test_rename_table_collision_explains_new_model_took_over_old_name() -> None:
    old_snap = _make_table_snap(
        "entry",
        cols=(pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=False),),
    )
    new_old_snap = _make_table_snap(
        "entry",
        cols=(pgdm.ColumnSnapshot(name="kind", pg_type="text", nullable=False),),
    )
    renamed_snap = _make_table_snap(
        "ledger_entry",
        cols=(pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=False),),
    )
    current = pgdm.SchemaSnapshot(schema="public", tables={"entry": old_snap})
    desired = pgdm.SchemaSnapshot(
        schema="public",
        tables={"entry": new_old_snap, "ledger_entry": renamed_snap},
    )

    with pytest.raises(ValueError, match="new model took over the old table name 'entry'"):
        _plan_mod.diff_snapshots_with_renames(
            current, desired, rename_tables=("entry=ledger_entry",)
        )

    ops = (pgdm.CreateTable(table=renamed_snap),)
    with pytest.raises(ValueError, match="new model took over the old table name 'entry'"):
        _plan_mod.apply_rename_overrides(
            ops,
            schema="public",
            current=current,
            rename_tables=("entry=ledger_entry",),
        )


async def test_render_offline_prints_plan_hazards_to_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod_file = tmp_path / "render_hazard_app.py"
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    mod_file.write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from pgdorm.migrate._catalog import ColumnSnapshot, TableSnapshot\n"
        "from pgdorm.migrate._plan import CreateTable\n"
        'class Ticket(pgd.Table, schema="public"):\n'
        "    ticket_id: pgd.Col[int] = pgd.pk()\n"
        "    title: pgd.Col[str] = pgd.col()\n"
        "    priority: pgd.Col[int] = pgd.col()\n"
        "_INITIAL_TBL = TableSnapshot(\n"
        "    name='ticket',\n"
        "    schema='public',\n"
        "    columns=(\n"
        "        ColumnSnapshot(name='ticket_id', pg_type='bigint', nullable=False, "
        "primary_key=True, identity=True),\n"
        "        ColumnSnapshot(name='title', pg_type='text', nullable=False),\n"
        "    ),\n"
        "    primary_key_columns=('ticket_id',),\n"
        ")\n"
        "M1 = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='init',\n"
        "    ops=(CreateTable(table=_INITIAL_TBL),),\n"
        ")\n"
        f"APP = pgdm.MigrationApp(tables=(Ticket,), schema='public', migrations=(M1,), "
        f"migrations_dir=Path({str(mig_dir)!r}))\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.chdir(tmp_path)
    importlib.invalidate_caches()
    try:
        rc = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--app",
                "render_hazard_app:APP",
                "--offline",
                "--title",
                "add priority",
            ]
        )
        assert rc == 0
        captured = capsys.readouterr()
        assert "Wrote " in captured.out
        assert "HAZARD [" in captured.err
        assert "add_not_null_without_default" in captured.err
    finally:
        sys.modules.pop("render_hazard_app", None)


async def test_render_online_prints_plan_hazards_to_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = pgdm.compile_plan(
        (
            pgdm.AddColumn(
                table="ticket",
                column=pgdm.ColumnSnapshot(name="priority", pg_type="bigint", nullable=False),
            ),
        ),
        schema="public",
        title="add priority",
    )
    assert "add_not_null_without_default" in _cli_format.format_plan_hazards(plan)

    app = pgdm.MigrationApp(schema="public", migrations_dir=tmp_path)

    async def _fake_plan_with_live(
        *args: object, **kwargs: object
    ) -> tuple[pgdm.MigrationPlan, None]:
        return plan, None

    monkeypatch.setattr(app, "_plan_with_live", _fake_plan_with_live)
    fake_pool = Pool.__new__(Pool)
    rc = await _cli_online._handle_render_online(
        _cli_types.RenderCmd(title="add priority", stdout=True),
        app,
        fake_pool,
        "public",
        pgdm.MigrationPolicy(),
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "= pgdm.Migration(" in captured.out
    assert "HAZARD [" in captured.err
    assert "add_not_null_without_default" in captured.err
