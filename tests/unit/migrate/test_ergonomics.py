from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm.migrate._exec import _group_steps
from pgdorm.migrate._plan import apply_rename_overrides, format_rename_hints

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
    assert await pgm.run_cli(["init", "--package", "mydorm", "--project-dir", str(tmp_path)]) == 0
    assert (tmp_path / "pyproject.toml").is_file()
    assert (tmp_path / "mydorm" / "db.py").is_file()
    models_src = (tmp_path / "mydorm" / "models.py").read_text(encoding="utf-8")
    db_src = (tmp_path / "mydorm" / "db.py").read_text(encoding="utf-8")
    assert "pg.pk()" in models_src
    assert "default=pg.identity()" not in models_src
    assert "SCHEMA = pg.Registry(Region, Dormitory)" in models_src
    assert "pgm.MigrationApp(\n    SCHEMA," in db_src
    assert await pgm.run_cli(["init", "--package", "mydorm", "--project-dir", str(tmp_path)]) == 0
    assert "Nothing to create" in capsys.readouterr().out

    # 2. pgdorm migration new (stdout + --dir)
    assert await pgm.run_cli(["migration", "new", "--title", "backfill_phones"]) == 0
    assert "MIGRATION = pgm.Migration(" in capsys.readouterr().out
    migs_dir = tmp_path / "mydorm" / "migrations"
    assert (
        await pgm.run_cli(
            ["migration", "new", "--title", "backfill_phones", "--dir", str(migs_dir)]
        )
        == 0
    )
    assert "Wrote " in capsys.readouterr().out


def test_rename_overrides_reorders_dependents_and_ranks_type_hints() -> None:
    current = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "region": pgm.TableSnapshot(
                name="region",
                columns=(
                    pgm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="phone", pg_type="text"),
                    pgm.ColumnSnapshot(name="rank_num", pg_type="integer"),
                    pgm.ColumnSnapshot(name="legacy_flag", pg_type="boolean"),
                ),
            ),
            "dormitory": pgm.TableSnapshot(
                name="dormitory",
                columns=(
                    pgm.ColumnSnapshot(name="dormitory_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            ),
        },
    )
    ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropColumn(table="region", column="phone"),
        pgm.DropColumn(table="region", column="rank_num"),
        pgm.DropColumn(table="region", column="legacy_flag"),
        pgm.AddColumn(table="region", column=pgm.ColumnSnapshot(name="phone_e164", pg_type="text")),
        pgm.AddColumn(table="region", column=pgm.ColumnSnapshot(name="rank_big", pg_type="bigint")),
        pgm.AddColumn(table="region", column=pgm.ColumnSnapshot(name="trace_id", pg_type="uuid")),
        pgm.CreateIndex(
            table="region",
            index=pgm.IndexSnapshot(
                name="idx_region_phone_e164",
                columns=("phone_e164",),
                where_sql="phone_e164 IS NOT NULL",
            ),
        ),
        pgm.CreateIndex(
            table="region",
            index=pgm.IndexSnapshot(
                name="idx_region_phone_lower",
                columns=("region_id", "expr_1"),
                exprs=(None, "lower(phone_e164)"),
            ),
        ),
        pgm.AddCheck(
            table="region",
            check=pgm.CheckSnapshot(name="ck_phone_nonempty", expr_sql="length(phone_e164) > 0"),
        ),
        pgm.DropTable(table="dormitory"),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="hostel",
                columns=(
                    pgm.ColumnSnapshot(name="hostel_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="code", pg_type="text"),
                ),
            )
        ),
        pgm.CreateIndex(
            table="hostel",
            index=pgm.IndexSnapshot(name="idx_hostel_code", columns=("code",)),
        ),
    )
    assert apply_rename_overrides(ops) == ops
    # Unmatched --rename / --rename-table overrides fail fast listing all unmatched flags
    with pytest.raises(
        ValueError,
        match=(
            r"matched no Drop/Add pair.*--rename 'region\.nope=other'"
            r".*--rename-table 'nope=other'"
        ),
    ):
        apply_rename_overrides(
            ops,
            renames=("region.nope=other",),
            rename_tables=("nope=other",),
        )

    # Type-aware column hints & Jaccard table-rename hints
    hints = format_rename_hints(ops, current=current)
    assert "dormitory -> hostel (try: --rename-table dormitory=hostel)" in hints
    assert "region.phone -> region.phone_e164" in hints
    assert "region.rank_num -> region.rank_big" in hints
    assert "legacy_flag -> region.trace_id" not in hints
    assert hints.index("region.phone -> region.phone_e164") < hints.index(
        "region.rank_num -> region.rank_big"
    )
    # Without `current`, all pairs remain eligible; with no Drop/Add pairs, returns empty string.
    assert "region.phone -> region.phone_e164" in format_rename_hints(ops)
    assert format_rename_hints((pgm.AnalyzeTable(table="region"),)) == ""

    rewritten = apply_rename_overrides(
        ops,
        schema="app",
        current=current,
        renames=("region.phone=phone_e164",),
        rename_tables=("dormitory=hostel",),
    )
    ren_col_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.RenameColumn) and op.new_name == "phone_e164"
    )
    idx_col_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.CreateIndex) and op.index.name == "idx_region_phone_e164"
    )
    idx_expr_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.CreateIndex) and op.index.name == "idx_region_phone_lower"
    )
    chk_col_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.AddCheck) and op.check.name == "ck_phone_nonempty"
    )
    assert ren_col_pos < idx_col_pos
    assert ren_col_pos < idx_expr_pos
    assert ren_col_pos < chk_col_pos

    ren_tbl_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.RenameTable) and op.new_name == "hostel"
    )
    idx_tbl_pos = next(
        i
        for i, op in enumerate(rewritten)
        if isinstance(op, pgm.CreateIndex) and op.index.name == "idx_hostel_code"
    )
    assert ren_tbl_pos < idx_tbl_pos

    for bad_renames, bad_tables in (
        (("badspec",), ()),
        (("nocol=new",), ()),
        ((".old=new",), ()),
        (("core.region.=new",), ()),
        (("core..old=new",), ()),
        (("a.b.c.old=new",), ()),
        (("region.old=a.b",), ()),
        ((), ("badspec",)),
        ((), ("=new",)),
        ((), ("core.=new",)),
        ((), ("a.b.c=new",)),
        ((), ("core.old=other.new",)),
    ):
        with pytest.raises(ValueError, match="Invalid --rename"):
            apply_rename_overrides(ops, renames=bad_renames, rename_tables=bad_tables)


def test_multischema_rename_overrides_and_table_rename_hints() -> None:
    current = pgm.SchemaSnapshot(
        schema="core",
        schemas=("core", "ops"),
        tables={
            "core.region": pgm.TableSnapshot(
                name="region",
                schema="core",
                columns=(
                    pgm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="phone", pg_type="text"),
                ),
            ),
            "ops.room": pgm.TableSnapshot(
                name="room",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="room_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="number", pg_type="text"),
                    pgm.ColumnSnapshot(name="floor", pg_type="integer"),
                ),
            ),
            "ops.pk_only": pgm.TableSnapshot(
                name="pk_only",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="pk_only_id", pg_type="bigint", primary_key=True),
                ),
            ),
            "ops.low_overlap": pgm.TableSnapshot(
                name="low_overlap",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="low_overlap_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="a", pg_type="text"),
                    pgm.ColumnSnapshot(name="b", pg_type="text"),
                ),
            ),
        },
    )
    ops: tuple[pgm.MigrationOp, ...] = (
        pgm.DropColumn(table="core.region", column="phone"),
        pgm.AddColumn(
            table="core.region",
            column=pgm.ColumnSnapshot(name="phone_e164", pg_type="text"),
        ),
        pgm.DropTable(table="room", schema="ops"),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="suite",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="suite_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="number", pg_type="text"),
                    pgm.ColumnSnapshot(name="floor", pg_type="integer"),
                    pgm.ColumnSnapshot(name="balcony", pg_type="boolean"),
                ),
            )
        ),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="room_clone",
                schema="core",
                columns=(
                    pgm.ColumnSnapshot(name="room_clone_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="number", pg_type="text"),
                    pgm.ColumnSnapshot(name="floor", pg_type="integer"),
                ),
            )
        ),
        pgm.DropTable(table="pk_only", schema="ops"),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="pk_only_new",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="pk_only_new_id", pg_type="bigint", primary_key=True),
                ),
            )
        ),
        pgm.DropTable(table="low_overlap", schema="ops"),
        pgm.CreateTable(
            table=pgm.TableSnapshot(
                name="unrelated",
                schema="ops",
                columns=(
                    pgm.ColumnSnapshot(name="unrelated_id", pg_type="bigint", primary_key=True),
                    pgm.ColumnSnapshot(name="a", pg_type="text"),
                    pgm.ColumnSnapshot(name="c", pg_type="text"),
                    pgm.ColumnSnapshot(name="d", pg_type="text"),
                ),
            )
        ),
        pgm.DropTable(table="ghost", schema="ops"),
    )

    hints = format_rename_hints(ops, current=current)
    assert "ops.room -> ops.suite (try: --rename-table ops.room=ops.suite)" in hints
    # Cross-schema table pair, PK-only pair, and <50% overlap pair are excluded
    assert "room_clone" not in hints
    assert "pk_only" not in hints
    assert "low_overlap" not in hints

    # Inherit schema on RHS (`ops.room=suite`) and schema-qualified column (`core.region.phone=...`)
    rewritten_inherit = apply_rename_overrides(
        ops,
        schema="core",
        current=current,
        renames=("core.region.phone=phone_e164",),
        rename_tables=("ops.room=suite",),
    )
    ren_col = next(op for op in rewritten_inherit if isinstance(op, pgm.RenameColumn))
    assert (ren_col.schema, ren_col.table, ren_col.old_name, ren_col.new_name) == (
        "core",
        "region",
        "phone",
        "phone_e164",
    )
    ren_tbl = next(op for op in rewritten_inherit if isinstance(op, pgm.RenameTable))
    assert (ren_tbl.schema, ren_tbl.old_name, ren_tbl.new_name) == ("ops", "room", "suite")

    # Explicit matching schema on RHS (`ops.room=ops.suite`) also preserves schema
    rewritten_explicit = apply_rename_overrides(
        ops,
        schema="core",
        current=current,
        rename_tables=("ops.room=ops.suite",),
    )
    ren_tbl2 = next(op for op in rewritten_explicit if isinstance(op, pgm.RenameTable))
    assert (ren_tbl2.schema, ren_tbl2.old_name, ren_tbl2.new_name) == ("ops", "room", "suite")


@pytest.mark.parametrize(
    "barrier_op",
    [
        pgm.RenameTable(old_name="guest", new_name="guest_v2"),
        pgm.RenameColumn(table="guest", old_name="phone", new_name="phone_e164"),
        pgm.AlterColumnType(table="guest", column="phone", old_type="text", new_type="varchar(64)"),
        pgm.DropColumn(table="guest", column="phone"),
        pgm.DropTable(table="guest"),
        pgm.DropSchema(schema="app"),
    ],
)
def test_group_steps_flushes_online_index_and_validate_before_structural_barriers(
    barrier_op: pgm.MigrationOp,
) -> None:
    idx_plan = pgm.compile_plan(
        (
            pgm.CreateIndex(
                table="guest",
                index=pgm.IndexSnapshot(name="idx_guest_phone", columns=("phone",)),
            ),
            barrier_op,
        ),
        schema="app",
        online=True,
    )
    idx_groups = _group_steps(idx_plan.steps)
    flat_idx_kinds = [step.op_kind for _, grp in idx_groups for _, step in grp]
    assert flat_idx_kinds == ["create_index", barrier_op.op_kind]

    chk_plan = pgm.compile_plan(
        (
            pgm.AddCheck(
                table="guest",
                check=pgm.CheckSnapshot(name="ck_guest_phone", expr_sql="length(phone) > 0"),
            ),
            barrier_op,
        ),
        schema="app",
        online=True,
    )
    chk_groups = _group_steps(chk_plan.steps)
    flat_chk_kinds = [step.op_kind for _, grp in chk_groups for _, step in grp]
    assert flat_chk_kinds == ["add_check", "validate_constraint", barrier_op.op_kind]

    drop_idx_plan = pgm.compile_plan(
        (pgm.DropIndex(table="guest", name="idx_guest_phone"), pgm.AnalyzeTable(table="guest")),
        schema="app",
        online=True,
    )
    assert [step.op_kind for _, grp in _group_steps(drop_idx_plan.steps) for _, step in grp] == [
        "drop_index",
        "analyze_table",
    ]
