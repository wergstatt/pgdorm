"""Unit tests for offline `render --from-empty` and `UpgradeDryRunPlan` models."""

import ast
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._exec as pgm_exec
from pgdorm.migrate._plan import apply_rename_overrides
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


async def test_render_defaults_to_app_migrations_dir_and_stdout_flag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    default_dir = tmp_path / "app_migrations"
    app_mod = tmp_path / "default_dir_dorm_app.py"
    app_mod.write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.dorm import Region\n\n"
        "APP = pgdm.MigrationApp(\n"
        "    pgd.Registry(Region),\n"
        '    schema="core",\n'
        f"    migrations_dir=Path({str(default_dir)!r}),\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    # --stdout prints to stdout without creating or writing into app.migrations_dir
    rc_out, out, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--stdout",
        "--title",
        "preview_only",
        "--app",
        "default_dir_dorm_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_out == 0, err
    assert "pgdm.Migration(" in out
    assert not default_dir.exists()

    # Without --dir or --stdout, render writes into app.migrations_dir automatically
    rc_write, write_msg, err_w = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "written_to_app_dir",
        "--app",
        "default_dir_dorm_app:APP",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_write == 0, err_w
    assert "Wrote " in write_msg
    assert len(list(default_dir.glob("*_written_to_app_dir.py"))) == 1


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


def test_unqualified_rename_preserves_matched_schema_and_rejects_ambiguity() -> None:
    col_new = pgdm.ColumnSnapshot(name="full_name", pg_type="text", nullable=False)
    # 1. Unqualified `--rename customer.name=full_name` on `sales.customer` keeps schema="sales".
    ops_second_schema = (
        pgdm.DropColumn(table="sales.customer", column="name"),
        pgdm.AddColumn(table="sales.customer", column=col_new),
    )
    rewritten = apply_rename_overrides(
        ops_second_schema, renames=("customer.name=full_name",), schema="aaa"
    )
    assert rewritten == (
        pgdm.RenameColumn(table="customer", schema="sales", old_name="name", new_name="full_name"),
    )

    # 2. Cross-schema Drop + Add (different schemas) is never erroneously paired
    ops_cross = (
        pgdm.DropColumn(table="aaa.customer", column="name"),
        pgdm.AddColumn(table="sales.customer", column=col_new),
    )
    with pytest.raises(ValueError, match="matched no Drop/Add pair"):
        apply_rename_overrides(ops_cross, renames=("customer.name=full_name",), schema="aaa")

    # 3. Matching table in two schemas raises an ambiguity error listing both schemas
    ops_ambig = (
        pgdm.DropColumn(table="aaa.customer", column="name"),
        pgdm.AddColumn(table="aaa.customer", column=col_new),
        pgdm.DropColumn(table="sales.customer", column="name"),
        pgdm.AddColumn(table="sales.customer", column=col_new),
    )
    with pytest.raises(ValueError, match=r"Ambiguous --rename .*aaa, sales.*<schema>\.customer"):
        apply_rename_overrides(ops_ambig, renames=("customer.name=full_name",), schema="aaa")

    # Qualifying resolves the ambiguity cleanly
    qual_ops = apply_rename_overrides(
        ops_ambig, renames=("sales.customer.name=full_name",), schema="aaa"
    )
    assert (
        pgdm.RenameColumn(table="customer", schema="sales", old_name="name", new_name="full_name")
        in qual_ops
    )

    # 4. Same schema preservation & ambiguity protection for unqualified `--rename-table`
    tbl_a = pgdm.TableSnapshot(name="client", schema="aaa")
    tbl_b = pgdm.TableSnapshot(name="client", schema="sales")
    tbl_second_schema = (
        pgdm.DropTable(table="sales.customer", schema="sales"),
        pgdm.CreateTable(table=tbl_b),
    )
    assert apply_rename_overrides(
        tbl_second_schema, rename_tables=("customer=client",), schema="aaa"
    ) == (pgdm.RenameTable(old_name="customer", new_name="client", schema="sales"),)
    tbl_ambig = (
        pgdm.DropTable(table="aaa.customer", schema="aaa"),
        pgdm.CreateTable(table=tbl_a),
        pgdm.DropTable(table="sales.customer", schema="sales"),
        pgdm.CreateTable(table=tbl_b),
    )
    with pytest.raises(
        ValueError, match=r"Ambiguous --rename-table .*aaa, sales.*<schema>\.customer=client"
    ):
        apply_rename_overrides(tbl_ambig, rename_tables=("customer=client",), schema="aaa")


def test_drift_report_pending_in_sync_and_cli_formatting() -> None:
    import importlib
    import json

    cli_fmt = importlib.import_module("pgdorm.migrate._cli._format")

    clean = pgdm.DriftReport(schema="public")
    assert clean.in_sync
    assert "in sync" in cli_fmt.format_drift(clean)

    pending_only = pgdm.DriftReport(
        schema="public",
        pending=(pgdm.DriftItem(kind="add_column", table="room", detail="Add column hostname"),),
    )
    assert not pending_only.in_sync
    text_pending = cli_fmt.format_drift(pending_only)
    assert "Pending model changes on schema 'public':" in text_pending
    assert "[add_column] room: Add column hostname" in text_pending
    assert "Drift detected" not in text_pending

    data_pending = json.loads(cli_fmt.format_drift(pending_only, as_json=True))
    assert data_pending["in_sync"] is False
    assert data_pending["items"] == []
    assert data_pending["pending"] == [
        {"kind": "add_column", "table": "room", "detail": "Add column hostname", "schema": None}
    ]

    both = pgdm.DriftReport(
        schema="public",
        items=(pgdm.DriftItem(kind="unexpected_column", table="room", detail="manual col"),),
        pending=(pgdm.DriftItem(kind="create_index", table="room", detail="new idx"),),
    )
    assert not both.in_sync
    text_both = cli_fmt.format_drift(both)
    assert "Drift detected on schema 'public':" in text_both
    assert "Pending model changes on schema 'public':" in text_both


def test_diff_snapshots_with_renames_auto_pk_fk_user_col_and_reachability() -> None:
    from pgdorm.migrate._plan import diff_snapshots_with_renames, verify_ops_reach_target

    cur_note = pgdm.TableSnapshot(
        name="note",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(name="note_id", pg_type="bigint", primary_key=True, identity=True),
            pgdm.ColumnSnapshot(name="title", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="body", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="old_col", pg_type="text", nullable=True),
        ),
        primary_key_columns=("note_id",),
        primary_key_name="pk__note__note_id",
        indexes=(pgdm.IndexSnapshot(name="ix__note__title", columns=("title",)),),
    )
    cur_att = pgdm.TableSnapshot(
        name="attachment",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(
                name="attachment_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="note_id", pg_type="bigint", nullable=False),
        ),
        primary_key_columns=("attachment_id",),
        primary_key_name="pk__attachment__attachment_id",
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk__attachment__note_id",
                columns=("note_id",),
                ref_schema="public",
                ref_table="note",
                ref_columns=("note_id",),
            ),
        ),
    )
    des_note = pgdm.TableSnapshot(
        name="desk_note",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(
                name="desk_note_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="title", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="content", pg_type="text", nullable=False),
            pgdm.ColumnSnapshot(name="added_col", pg_type="integer", nullable=True),
        ),
        primary_key_columns=("desk_note_id",),
        primary_key_name="pk__desk_note__desk_note_id",
        indexes=(pgdm.IndexSnapshot(name="ix__desk_note__title", columns=("title",)),),
    )
    des_att = pgdm.TableSnapshot(
        name="attachment",
        schema="public",
        columns=(
            pgdm.ColumnSnapshot(
                name="attachment_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="desk_note_id", pg_type="bigint", nullable=False),
        ),
        primary_key_columns=("attachment_id",),
        primary_key_name="pk__attachment__attachment_id",
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk__attachment__desk_note_id",
                columns=("desk_note_id",),
                ref_schema="public",
                ref_table="desk_note",
                ref_columns=("desk_note_id",),
            ),
        ),
    )
    cur = pgdm.SchemaSnapshot(schema="public", tables={"note": cur_note, "attachment": cur_att})
    des = pgdm.SchemaSnapshot(
        schema="public", tables={"desk_note": des_note, "attachment": des_att}
    )

    # Explicit PK/FK --rename duplicates are satisfied cleanly alongside user column rename
    ops = diff_snapshots_with_renames(
        cur,
        des,
        rename_tables=("note=desk_note",),
        renames=(
            "note.note_id=desk_note_id",
            "attachment.note_id=desk_note_id",
            "note.body=content",
        ),
    )
    assert ops[0] == pgdm.RenameTable(old_name="note", new_name="desk_note")
    assert pgdm.RenameColumn(table="desk_note", old_name="note_id", new_name="desk_note_id") in ops
    assert pgdm.RenameColumn(table="attachment", old_name="note_id", new_name="desk_note_id") in ops
    assert pgdm.RenameColumn(table="desk_note", old_name="body", new_name="content") in ops
    verify_ops_reach_target(cur, des, ops)

    # Incomplete ops fail reachability check
    with pytest.raises(pgdm.MigrationError, match="does not reach target schema"):
        verify_ops_reach_target(
            cur, des, (pgdm.RenameTable(old_name="note", new_name="desk_note"),)
        )

    # No-table-rename path delegates cleanly
    assert diff_snapshots_with_renames(cur, cur) == ()
    assert diff_snapshots_with_renames(
        pgdm.SchemaSnapshot(schema="public", tables={"note": cur_note}),
        pgdm.SchemaSnapshot(
            schema="public",
            tables={
                "note": pgdm.TableSnapshot(
                    name="note",
                    schema="public",
                    columns=(
                        cur_note.columns[0],
                        cur_note.columns[1],
                        pgdm.ColumnSnapshot(name="content", pg_type="text", nullable=False),
                        cur_note.columns[3],
                    ),
                    primary_key_columns=("note_id",),
                    primary_key_name="pk__note__note_id",
                    indexes=cur_note.indexes,
                )
            },
        ),
        renames=("note.body=content",),
    ) == (pgdm.RenameColumn(table="note", old_name="body", new_name="content"),)

    # Unmatched table/column renames and multi-schema ambiguity fail cleanly
    with pytest.raises(ValueError, match="matched no Drop/Add pair: --rename-table 'nope=x'"):
        diff_snapshots_with_renames(cur, des, rename_tables=("nope=x",))
    with pytest.raises(ValueError, match=r"matched no Drop/Add pair: --rename 'desk_note\.x=y'"):
        diff_snapshots_with_renames(
            cur, des, rename_tables=("note=desk_note",), renames=("desk_note.x=y",)
        )

    multi_cur = pgdm.SchemaSnapshot(
        schema="a",
        schemas=("a", "b"),
        tables={
            "a.note": pgdm.TableSnapshot(
                name="note", schema="a", columns=(pgdm.ColumnSnapshot(name="c1", pg_type="text"),)
            ),
            "b.note": pgdm.TableSnapshot(
                name="note", schema="b", columns=(pgdm.ColumnSnapshot(name="c1", pg_type="text"),)
            ),
        },
    )
    multi_des = pgdm.SchemaSnapshot(
        schema="a",
        schemas=("a", "b"),
        tables={
            "a.desk": pgdm.TableSnapshot(
                name="desk", schema="a", columns=(pgdm.ColumnSnapshot(name="c2", pg_type="text"),)
            ),
            "b.desk": pgdm.TableSnapshot(
                name="desk", schema="b", columns=(pgdm.ColumnSnapshot(name="c2", pg_type="text"),)
            ),
        },
    )
    with pytest.raises(ValueError, match=r"Ambiguous --rename-table 'note=desk'"):
        diff_snapshots_with_renames(multi_cur, multi_des, rename_tables=("note=desk",))
    with pytest.raises(ValueError, match=r"Ambiguous --rename 'desk.c1=c2'"):
        diff_snapshots_with_renames(
            multi_cur,
            multi_des,
            rename_tables=("a.note=desk", "b.note=desk"),
            renames=("desk.c1=c2",),
        )
    # Qualified multi-schema table + column renames resolve unambiguously
    m_ops = diff_snapshots_with_renames(
        multi_cur,
        multi_des,
        rename_tables=("a.note=desk", "b.note=desk"),
        renames=("a.note.c1=c2", "b.note.c1=c2"),
    )
    verify_ops_reach_target(multi_cur, multi_des, m_ops)


async def test_cli_offline_render_table_rename_emits_pk_and_column_renames(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    migs_dir = tmp_path / "migs"
    migs_dir.mkdir()
    init_plan = pgdm.compile_plan(
        (
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="note",
                    schema="public",
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="note_id", pg_type="bigint", primary_key=True, identity=True
                        ),
                        pgdm.ColumnSnapshot(name="body", pg_type="text", nullable=False),
                    ),
                    primary_key_columns=("note_id",),
                    primary_key_name="pk__note__note_id",
                )
            ),
        ),
        schema="public",
        version="20260101_aaaaaa",
        title="init",
    )
    (migs_dir / f"{init_plan.slug}.py").write_text(
        pgdm.render_python_migration(init_plan), encoding="utf-8"
    )
    mod_name = "offline_tbl_rename_app_mod"
    (tmp_path / f"{mod_name}.py").write_text(
        "from pathlib import Path\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        'class DeskNote(pgd.Table, schema="public"):\n'
        "    desk_note_id: pgd.Col[int] = pgd.pk()\n"
        "    content: pgd.Col[str]\n\n"
        "APP = pgdm.MigrationApp(\n"
        f"    tables=(DeskNote,), schema='public', migrations_dir=Path({str(migs_dir)!r})\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        rc = await pgdm.run_cli(
            [
                "migration",
                "render",
                "--offline",
                "--title",
                "rename_note",
                "--rename-table",
                "note=desk_note",
                "--rename",
                "note.body=content",
                "--app",
                f"{mod_name}:APP",
                "--dir",
                str(migs_dir),
                "--config",
                str(tmp_path / "missing.toml"),
            ]
        )
        captured = capsys.readouterr()
        assert rc == 0, captured.err
        rendered_files = sorted(migs_dir.glob("*_rename_note.py"))
        assert len(rendered_files) == 1
        src = rendered_files[0].read_text(encoding="utf-8")
        assert "RenameTable" in src
        assert 'old_name="note_id", new_name="desk_note_id"' in src
        assert 'old_name="body", new_name="content"' in src
    finally:
        sys.modules.pop(mod_name, None)
