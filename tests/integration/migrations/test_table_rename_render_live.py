"""Live PostgreSQL tests for table rename rendering and upgrading (data + FK preservation)."""

import importlib
import sys
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _write_v1_app(tmp_path: Path, mod_name: str, migs_dir: Path) -> None:
    (tmp_path / f"{mod_name}.py").write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        'class FrontDeskNote(pgd.Table, schema="public"):\n'
        "    front_desk_note_id: pgd.Col[int] = pgd.pk()\n"
        "    title: pgd.Col[str]\n"
        "    body: pgd.Col[str] = pgd.col(default='')\n"
        "    legacy_flag: pgd.Col[bool] = pgd.col(default=False)\n\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (pgd.Index(cls.title),)\n\n"
        'class NoteAttachment(pgd.Table, schema="public"):\n'
        "    note_attachment_id: pgd.Col[int] = pgd.pk()\n"
        "    front_desk_note_id: pgd.Col[int] = pgd.fk(\n"
        "        FrontDeskNote, on_delete=pgd.enums.OnDelete.CASCADE\n"
        "    )\n"
        "    filename: pgd.Col[str]\n\n"
        "APP = pgdm.MigrationApp(\n"
        "    tables=(FrontDeskNote, NoteAttachment),\n"
        '    schema="public",\n'
        f"    migrations_dir=Path({str(migs_dir)!r}),\n"
        ")\n",
        encoding="utf-8",
    )


def _write_v2_app(tmp_path: Path, mod_name: str, migs_dir: Path) -> None:
    (tmp_path / f"{mod_name}.py").write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        'class DeskNote(pgd.Table, schema="public"):\n'
        "    desk_note_id: pgd.Col[int] = pgd.pk()\n"
        "    title: pgd.Col[str]\n"
        "    content: pgd.Col[str] = pgd.col(default='')\n"
        "    priority: pgd.Col[int] = pgd.col(default=1)\n\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (pgd.Index(cls.title),)\n\n"
        'class NoteAttachment(pgd.Table, schema="public"):\n'
        "    note_attachment_id: pgd.Col[int] = pgd.pk()\n"
        "    desk_note_id: pgd.Col[int] = pgd.fk(\n"
        "        DeskNote, on_delete=pgd.enums.OnDelete.CASCADE\n"
        "    )\n"
        "    filename: pgd.Col[str]\n\n"
        "APP = pgdm.MigrationApp(\n"
        "    tables=(DeskNote, NoteAttachment),\n"
        '    schema="public",\n'
        f"    migrations_dir=Path({str(migs_dir)!r}),\n"
        ")\n",
        encoding="utf-8",
    )


async def test_render_and_upgrade_table_rename_with_data_fk_and_column_changes(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recipe 7: rename table with live rows, referencing FK, plus add/drop/rename columns."""
    migs_dir = tmp_path / "migs"
    mod_v1_name = "table_rename_v1_app"
    mod_v2_name = "table_rename_v2_app"
    _write_v1_app(tmp_path, mod_v1_name, migs_dir)
    _write_v2_app(tmp_path, mod_v2_name, migs_dir)
    monkeypatch.syspath_prepend(str(tmp_path))

    try:
        mod_v1 = importlib.import_module(mod_v1_name)
        mod_v2 = importlib.import_module(mod_v2_name)

        common_v1 = [
            "--app",
            f"{mod_v1_name}:APP",
            "--dsn",
            pg_db.dsn,
            "--schema",
            "public",
            "--pool-mode",
            pg_info.pool_mode,
            "--config",
            str(tmp_path / "missing.toml"),
        ]
        common_v2 = [
            "--app",
            f"{mod_v2_name}:APP",
            "--dsn",
            pg_db.dsn,
            "--schema",
            "public",
            "--pool-mode",
            pg_info.pool_mode,
            "--config",
            str(tmp_path / "missing.toml"),
        ]

        # 1. Render initial migration from empty and apply via upgrade
        rc, _, err = await _invoke(
            capsys,
            "migration",
            "render",
            "--from-empty",
            "--title",
            "init_notes",
            "--dir",
            str(migs_dir),
            *common_v1,
        )
        assert rc == 0, err
        rc, _, err = await _invoke(capsys, "migration", "upgrade", *common_v1)
        assert rc == 0, err

        # Insert live rows in both the renamed table and the referencing child table
        note = await pg_db.insert(
            mod_v1.FrontDeskNote(title="Welcome", body="Keep this text", legacy_flag=True)
        )
        await pg_db.insert(
            mod_v1.NoteAttachment(
                front_desk_note_id=note.front_desk_note_id, filename="handbook.pdf"
            )
        )

        # 2a. Online render without --rename / --no-rename detects the likely rename and exits 2
        rc_hint, _, err_hint = await _invoke(
            capsys,
            "migration",
            "render",
            "--title",
            "blocked_online_rename",
            "--stdout",
            *common_v2,
        )
        assert rc_hint == 2
        assert "--rename-table" in err_hint
        assert "--no-rename" in err_hint

        # 2b. Passing --no-rename bypasses rename hints online and renders Drop+Create to stdout
        rc_no_ren, out_no_ren, err_no_ren = await _invoke(
            capsys,
            "migration",
            "render",
            "--title",
            "explicit_no_rename",
            "--no-rename",
            "--stdout",
            *common_v2,
        )
        assert rc_no_ren == 0, err_no_ren
        assert "pgdm.DropTable(" in out_no_ren
        assert "pgdm.CreateTable(" in out_no_ren

        # 2c. Render table rename + column rename + column add + column drop + referencing FK
        rc, out, err = await _invoke(
            capsys,
            "migration",
            "render",
            "--title",
            "rename_front_desk_note",
            "--rename-table",
            "front_desk_note=desk_note",
            "--rename",
            "front_desk_note.body=content",
            "--dir",
            str(migs_dir),
            *common_v2,
        )
        assert rc == 0, err
        assert "Wrote " in out

        # 3. Apply the rendered migration with --allow-breaking --allow-destructive
        rc, _, err = await _invoke(
            capsys,
            "migration",
            "upgrade",
            "--allow-breaking",
            "--allow-destructive",
            *common_v2,
        )
        assert rc == 0, err

        # 4. Data and FK relationships are 100% preserved
        notes = await pg_db.all(pgd.select(mod_v2.DeskNote))
        assert len(notes) == 1
        assert notes[0].title == "Welcome"
        assert notes[0].content == "Keep this text"
        assert notes[0].priority == 1

        atts = await pg_db.all(pgd.select(mod_v2.NoteAttachment))
        assert len(atts) == 1
        assert atts[0].desk_note_id == notes[0].desk_note_id
        assert atts[0].filename == "handbook.pdf"

        # 5. Final plan is completely empty
        plan_after = await pgdm.plan_migration(
            pg_db, (mod_v2.DeskNote, mod_v2.NoteAttachment), schema="public"
        )
        assert plan_after.is_empty, (
            f"Expected empty plan after table rename, got {plan_after.ops!r}"
        )
    finally:
        sys.modules.pop(mod_v1_name, None)
        sys.modules.pop(mod_v2_name, None)
