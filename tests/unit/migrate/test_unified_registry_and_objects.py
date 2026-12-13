"""Unit tests for unified pg.Registry, PolicySnapshot, baseline guards, and CLI plan --check."""

from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import (
    Booking,
    Dormitory,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    Region,
    Room,
    RoomCategoryType,
    SecurityDeskLog,
    StageGuestFeed,
    immutable_unaccent,
    nightly_price,
)

pytestmark = pytest.mark.unit


def test_unified_registry_tables_views_routines_and_guards() -> None:
    reg = pg.Registry(
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        DormitoryHeadcount,
        views=(DormitoryRevenue,),
        routines=(immutable_unaccent, nightly_price),
    )
    reg.register(DormitoryHeadcount, views=(DormitoryHeadcount,), routines=(immutable_unaccent,))
    assert reg.tables == (Region, Dormitory, RoomCategoryType, Room)
    assert reg.views == (DormitoryHeadcount, DormitoryRevenue)
    assert reg.routines == (immutable_unaccent, nightly_price)
    assert reg.schemas() == ("core", "desk", "ops")
    assert pg.Registry().schemas(default_schema="app") == ("app",)

    prev_frozen = {t: t.__pg_frozen__ for t in reg.tables}
    try:
        frozen = reg.freeze()
        assert frozen.tables == reg.tables
        assert frozen.views == reg.views
        assert frozen.routines == reg.routines
        assert frozen.schemas() == ("core", "desk", "ops")
        assert frozen.get("dormitory", schema="core") is Dormitory
        assert "<svg" in frozen.to_svg_erd()

        with pytest.raises(pg.SchemaLintError, match="already-frozen"):
            reg.register(Guest)
        with pytest.raises(pg.SchemaLintError, match="concrete"):
            pg.Registry(SecurityDeskLog)
        with pytest.raises(pg.SchemaLintError, match="views="):
            pg.Registry(views=(Room,))
        with pytest.raises(pg.SchemaLintError, match="routines="):
            pg.Registry(routines=(Room,))  # ty: ignore[invalid-argument-type]

        # MigrationApp auto-infers schemas from Registry and validates positional arg
        app = pgm.MigrationApp(reg, tables=(StageGuestFeed,))
        assert app.schemas == ("core", "desk", "ops")
        assert app.views == (DormitoryHeadcount, DormitoryRevenue)
        assert app.routines == (immutable_unaccent, nightly_price)

        with pytest.raises(TypeError, match="MigrationApp positional argument"):
            pgm.MigrationApp((Room,))  # ty: ignore[invalid-argument-type]
        with pytest.raises(ValueError, match="at least one"):
            pgm.MigrationApp(tables=(Room,))

        # Guided TypeError on bare tuple/list and mixed Registry+table in snapshot_from_tables
        with pytest.raises(TypeError, match="bare tuple"):
            pgm.snapshot_from_tables((Room,), schema="core")  # ty: ignore[invalid-argument-type]
        with pytest.raises(TypeError, match=r"either a single pg\.Registry"):
            pgm.snapshot_from_tables(reg, Guest, schema="core")
        assert pgm.snapshot_from_tables(frozen, schema="core").views
    finally:
        for tbl, was_frozen in prev_frozen.items():
            tbl.__pg_frozen__ = was_frozen


def test_single_non_public_schema_emits_create_schema_and_applies_idempotently() -> None:
    desired = pgm.snapshot_from_tables(Region, schema="core")
    assert desired.schemas == ("core",)

    empty = pgm.SchemaSnapshot(schema="core", tables={})
    ops = pgm.diff_snapshots(empty, desired)
    assert ops[0] == pgm.CreateSchema(schema="core", if_not_exists=True)

    applied = pgm.apply_ops(empty, ops)
    assert "core" in applied.schemas
    assert pgm.diff_snapshots(applied, desired) == ()


def test_full_policy_snapshot_ddl_serialization_hash_and_reversibility() -> None:
    pol = pgm.PolicySnapshot(
        name="tenant_insert",
        permissive=False,
        cmd="INSERT",
        roles=("app_writer", "PUBLIC"),
        using_sql=None,
        with_check_sql="dormitory_id > 0",
    )
    assert pgm.PolicySnapshot.from_dict(pol.to_dict()) == pol

    # Legacy list[str] and full dict policy snapshots both deserialize cleanly
    legacy_tbl = pgm.TableSnapshot.from_dict(
        {
            "name": "guest",
            "columns": [{"name": "guest_id", "pg_type": "bigint", "primary_key": True}],
            "policies": ["legacy_p", pol.to_dict()],
        }
    )
    assert legacy_tbl.policies == (pgm.PolicySnapshot(name="legacy_p"), pol)

    op = pgm.CreatePolicy(
        table="desk.guest",
        name="tenant_insert",
        with_check_sql="dormitory_id > 0",
        cmd="INSERT",
        permissive=False,
        roles=("app_writer", "PUBLIC"),
    )
    plan = pgm.compile_plan((op,), schema="desk", title="add_policy")
    sql = plan.steps[0].sql or ""
    assert "AS RESTRICTIVE" in sql
    assert "FOR INSERT" in sql
    assert "TO app_writer, PUBLIC" in sql
    assert "WITH CHECK (dormitory_id > 0)" in sql
    assert "USING" not in sql

    with pytest.raises(ValueError, match="requires at least one of"):
        pgm.compile_plan((pgm.CreatePolicy(table="guest", name="bad"),), schema="desk")
    with pytest.raises(ValueError, match="invalid RLS policy command"):
        pgm.compile_plan(
            (pgm.CreatePolicy(table="guest", name="bad", using_sql="true", cmd="TRUNCATE"),),
            schema="desk",
        )

    snap0 = pgm.snapshot_from_tables(Guest, schema="desk")
    snap1 = op.apply(snap0)
    assert snap0.canonical_hash != snap1.canonical_hash
    # Qualified table in another schema does not match single-schema snapshot
    assert (
        pgm.CreatePolicy(table="other.guest", name="p_miss", using_sql="true").apply(snap0) == snap0
    )
    rev = pgm.DropPolicy(table="desk.guest", name="tenant_insert").reverse(snap1)
    assert rev == (op,)


def test_legacy_routine_edge_cases_and_registry_schemas() -> None:
    class _BlankRoutine:
        schema = "custom_fn_ns"
        sql = ""

        def to_ddl(self) -> object:
            return ()

    class _NonFuncRoutine:
        schema = None
        sql = "SELECT 1;"

        def to_ddl(self) -> object:
            return ()

    blank = _BlankRoutine()
    non_func = _NonFuncRoutine()
    reg = pg.Registry(Region, routines=(non_func, blank))
    assert reg.schemas() == ("core", "custom_fn_ns")
    app = pgm.MigrationApp(reg, schemas=("core",))
    assert app.schemas == ("core",)
    app_inferred = pgm.MigrationApp(pg.Registry(Region, routines=(non_func,)))
    assert app_inferred.schemas == ("core",)
    snap = pgm.snapshot_from_tables(reg, schema="core")
    assert snap.functions == ()


async def test_cli_offline_plan_check_exit_codes(tmp_path: Path) -> None:
    app_mod = tmp_path / "offline_check_app.py"
    app_mod.write_text(
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n"
        "from tests.test_support.dorm import Region\n"
        "REG = pg.Registry(Region)\n"
        f"APP = pgm.MigrationApp(REG, migrations_dir={str(tmp_path / 'empty_migs')!r})\n",
        encoding="utf-8",
    )
    import sys

    sys.path.insert(0, str(tmp_path))
    try:
        # Pending table creation -> --offline --check exits 2
        rc_pending = await pgm.run_cli(
            ["plan", "--app", "offline_check_app:APP", "--offline", "--check"]
        )
        assert rc_pending == 2
    finally:
        sys.path.remove(str(tmp_path))

    # Verify clean --offline --check returns 0 with an empty-diff app
    app_clean = tmp_path / "offline_clean_app.py"
    mig_dir = tmp_path / "clean_migs"
    mig_dir.mkdir()
    desired = pgm.snapshot_from_tables(Region, schema="core")
    init_ops = pgm.diff_snapshots(pgm.SchemaSnapshot(schema="core", tables={}), desired)
    init_plan = pgm.compile_plan(init_ops, schema="core", version="20260501_000001", title="init")
    (mig_dir / f"{init_plan.slug}.py").write_text(
        pgm.render_python_migration(init_plan), encoding="utf-8"
    )
    app_clean.write_text(
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n"
        "from tests.test_support.dorm import Region\n"
        f"APP = pgm.MigrationApp(pg.Registry(Region), migrations_dir={str(mig_dir)!r})\n",
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    try:
        rc_clean = await pgm.run_cli(
            ["plan", "--app", "offline_clean_app:APP", "--offline", "--check"]
        )
        assert rc_clean == 0
    finally:
        sys.path.remove(str(tmp_path))


def test_migration_policy_and_options_defaults() -> None:
    pol = pgm.MigrationPolicy()
    assert pol.online is True
    assert pol.verify_checksums is True
    assert pol.allow_newer_migrations is False
    assert pol.views == ()
    assert pol.routines == ()

    s_opt = pgm.SuggestOptions(modernize=True, promote_type_tables=True)
    assert s_opt.modernize is True
    assert s_opt.promote_type_tables is True

    sc_opt = pgm.ScaffoldOptions(modernize=True, emit_app=False)
    assert sc_opt.modernize is True
    assert sc_opt.emit_app is False
    assert Booking.__triggers__()


def test_canon_programmable_and_verify_edge_branches(tmp_path: Path) -> None:
    import importlib

    canon_mod = importlib.import_module("pgdorm.migrate._catalog._canon")
    verify_mod = importlib.import_module("pgdorm.migrate._exec._verify")

    # 1. _index_func_names handles mixed (None, expr) index tuples; _canon_programmable_ddls
    #    handles installed_extensions=None; _merge_canon_indexes handles empty & missing live table.
    tbl = pgm.TableSnapshot(
        name="region",
        schema="core",
        columns=(pgm.ColumnSnapshot(name="code", pg_type="text"),),
        indexes=(
            pgm.IndexSnapshot(
                name="ix_mixed_expr",
                columns=("code",),
                exprs=(None, "lower(code)"),
            ),
        ),
    )
    snap = pgm.SchemaSnapshot(schema="core", schemas=("core",), tables={"region": tbl})
    assert "lower" in canon_mod._index_func_names(snap)
    ddls, canon_idxs = canon_mod._canon_programmable_ddls(snap, installed_extensions=None)
    assert ddls
    assert canon_mod._merge_canon_indexes(snap, snap, set()) == snap.tables
    empty_live = pgm.SchemaSnapshot(schema="core", schemas=("core",), tables={})
    merged = canon_mod._merge_canon_indexes(snap, empty_live, {("region", "ix_mixed_expr")})
    assert merged["region"] == tbl
    assert canon_idxs == set()

    # 2. resolve_managed_schemas skips non-SqlFunction routines (e.g. LegacyRoutines).
    sql_path = tmp_path / "legacy.sql"
    sql_path.write_text(
        "CREATE OR REPLACE FUNCTION core.noop() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;",
        encoding="utf-8",
    )
    leg = pgm.legacy_routines(sql_path)
    assert verify_mod.resolve_managed_schemas("core", (Region,), routines=(leg,)) == ("core",)
