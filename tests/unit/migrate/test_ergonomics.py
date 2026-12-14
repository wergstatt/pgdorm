import sys
from pathlib import Path

import pytest

import pgdorm.migrate as pgm


def test_discover_migrations_orders_and_validates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_dir = tmp_path / "migs_ok"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "_helper.py").write_text("X = 1\n", encoding="utf-8")
    (pkg_dir / "m2.py").write_text(
        "import pgdorm.migrate as pgm\n"
        'MIGRATION = pgm.Migration(version="20260102_000000_b", title="second", ops=())\n',
        encoding="utf-8",
    )
    (pkg_dir / "m1.py").write_text(
        "import pgdorm.migrate as pgm\n"
        'MIGRATION = pgm.Migration(version="20260101_000000_a", title="first", ops=())\n'
        "ALIAS = MIGRATION\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    found = pgm.discover_migrations("migs_ok")
    assert [m.version for m in found] == ["20260101_000000_a", "20260102_000000_b"]


def test_discover_migrations_rejects_non_package_and_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "not_a_pkg.py").write_text("X = 1\n", encoding="utf-8")
    dup_dir = tmp_path / "migs_dup"
    dup_dir.mkdir()
    (dup_dir / "__init__.py").write_text("", encoding="utf-8")
    for fname in ("a.py", "b.py"):
        (dup_dir / fname).write_text(
            "import pgdorm.migrate as pgm\n"
            'MIGRATION = pgm.Migration(version="20260101_000000_dup", title="dup", ops=())\n',
            encoding="utf-8",
        )
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ValueError, match="not a package"):
        pgm.discover_migrations("not_a_pkg")
    with pytest.raises(pgm.HistoryDivergenceError, match="Duplicate migration version"):
        pgm.discover_migrations("migs_dup")


async def test_cli_init_new_offline_plan_render_and_renames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. pgdorm init (fresh + idempotent)
    assert await pgm.run_cli(["init", "--package", "mydorm", "--dir", str(tmp_path)]) == 0
    assert (tmp_path / "pyproject.toml").is_file()
    assert (tmp_path / "mydorm" / "db.py").is_file()
    models_src = (tmp_path / "mydorm" / "models.py").read_text(encoding="utf-8")
    db_src = (tmp_path / "mydorm" / "db.py").read_text(encoding="utf-8")
    assert "pg.pk()" in models_src
    assert "default=pg.identity()" not in models_src
    assert "SCHEMA = pg.Registry(Region, Dormitory)" in models_src
    assert "pgm.MigrationApp(\n    SCHEMA," in db_src
    assert await pgm.run_cli(["init", "--package", "mydorm", "--dir", str(tmp_path)]) == 0
    assert "Nothing to create" in capsys.readouterr().out

    # 2. pgdorm migration new (stdout + --out-dir)
    assert await pgm.run_cli(["migration", "new", "--title", "backfill_phones"]) == 0
    assert "MIGRATION = pgm.Migration(" in capsys.readouterr().out
    migs_dir = tmp_path / "mydorm" / "migrations"
    assert (
        await pgm.run_cli(
            ["migration", "new", "--title", "backfill_phones", "--out-dir", str(migs_dir)]
        )
        == 0
    )
    assert "Wrote " in capsys.readouterr().out

    # 3. pgdorm plan --offline & migration render --offline
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("mydorm", "mydorm.db", "mydorm.models", "mydorm.migrations"):
        sys.modules.pop(name, None)
    assert await pgm.run_cli(["plan", "--offline", "--app", "mydorm.db:APP"]) == 0
    assert "region" in capsys.readouterr().out
    assert await pgm.run_cli(["plan", "--offline", "--app", "mydorm.db:APP", "--json"]) == 0
    assert '"steps"' in capsys.readouterr().out
    assert (
        await pgm.run_cli(
            [
                "plan",
                "--offline",
                "--app",
                "mydorm.db:APP",
                "--ignore-table",
                "region",
                "--ignore-table",
                "dormitory",
            ]
        )
        == 0
    )
    assert "0 steps" in capsys.readouterr().out
    assert (
        await pgm.run_cli(
            ["migration", "render", "--offline", "--title", "init", "--app", "mydorm.db:APP"]
        )
        == 0
    )
    rendered_json = capsys.readouterr().out
    assert '"schema_version": 1' in rendered_json
    parsed_mig = pgm.Migration.from_json(rendered_json)
    assert parsed_mig.title == "init"
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "init",
                "--format",
                "python",
                "--app",
                "mydorm.db:APP",
            ]
        )
        == 0
    )
    assert "= pgm.Migration(" in capsys.readouterr().out
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "init",
                "--var-name",
                "M_INIT",
                "--app",
                "mydorm.db:APP",
            ]
        )
        == 0
    )
    assert "M_INIT = pgm.Migration(" in capsys.readouterr().out
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "init",
                "--format",
                "json",
                "--var-name",
                "M_INIT",
                "--app",
                "mydorm.db:APP",
            ]
        )
        == 1
    )
    assert "--var-name" in capsys.readouterr().err
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "init",
                "--out-dir",
                str(migs_dir),
                "--app",
                "mydorm.db:APP",
            ]
        )
        == 0
    )
    out_write = capsys.readouterr().out
    assert "Wrote " in out_write
    assert ".json" in out_write

    # 4. Column rename hint + --rename & --rename-table in offline render
    (tmp_path / "mydorm" / "models.py").write_text(
        "from datetime import date\n"
        "import pgdorm as pg\n"
        "from pgdorm import Col\n\n\n"
        'class Region(pg.Table, schema="public"):\n'
        "    region_id: Col[int] = pg.pk()\n"
        "    code: Col[str] = pg.col(unique=True)\n"
        "    label: Col[str]\n\n\n"
        'class Hostel(pg.Table, schema="public"):\n'
        "    hostel_id: Col[int] = pg.pk()\n"
        "    name: Col[str]\n\n\n"
        "SCHEMA = pg.Registry(Region, Hostel)\n",
        encoding="utf-8",
    )
    for name in list(sys.modules):
        if name == "mydorm" or name.startswith("mydorm."):
            sys.modules.pop(name, None)
    assert await pgm.run_cli(["plan", "--offline", "--app", "mydorm.db:APP"]) == 0
    assert "region.name -> region.label" in capsys.readouterr().out
    assert (
        await pgm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "rename_demo",
                "--rename",
                "region.name=label",
                "--rename",
                "region.nope=other",
                "--rename-table",
                "dormitory=hostel",
                "--rename-table",
                "nope=other",
                "--app",
                "mydorm.db:APP",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert '"op": "rename_column"' in out
    assert '"op": "rename_table"' in out

    # 5. Invalid --rename / --rename-table specs raise ValueError
    for bad_flag, bad_val in (
        ("--rename", "badspec"),
        ("--rename", ".old=new"),
        ("--rename-table", "badspec"),
        ("--rename-table", "=new"),
    ):
        with pytest.raises(ValueError, match="Invalid --rename"):
            await pgm.run_cli(
                [
                    "migration",
                    "render",
                    "--offline",
                    "--title",
                    "bad",
                    bad_flag,
                    bad_val,
                    "--app",
                    "mydorm.db:APP",
                ]
            )
