from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm.migrate._cli._commands import apply_rename_overrides, format_rename_hints

pytestmark = pytest.mark.unit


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


async def test_cli_init_new_and_version_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 0. pgdorm --version
    assert await pgm.run_cli(["--version"]) == 0
    assert "pgdorm " in capsys.readouterr().out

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


def test_rename_overrides_and_hints() -> None:
    ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropColumn(table="region", column="name"),
        pgm.AddColumn(table="region", column=pgm.ColumnSnapshot(name="label", pg_type="text")),
        pgm.DropTable(table="dormitory"),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="hostel",
                columns=(pgm.ColumnSnapshot(name="hostel_id", pg_type="bigint", primary_key=True),),
            )
        ),
    )
    assert apply_rename_overrides(ops) == ops
    hints = format_rename_hints(ops)
    assert "region.name -> region.label" in hints

    rewritten = apply_rename_overrides(
        ops,
        renames=("region.name=label", "region.nope=other"),
        rename_tables=("dormitory=hostel", "nope=other"),
    )
    assert any(isinstance(op, pgm.RenameColumn) and op.new_name == "label" for op in rewritten)
    assert any(isinstance(op, pgm.RenameTable) and op.new_name == "hostel" for op in rewritten)

    for bad_renames, bad_tables in (
        (("badspec",), ()),
        ((".old=new",), ()),
        ((), ("badspec",)),
        ((), ("=new",)),
    ):
        with pytest.raises(ValueError, match="Invalid --rename"):
            apply_rename_overrides(ops, renames=bad_renames, rename_tables=bad_tables)
