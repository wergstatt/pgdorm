"""Pure unit tests for closed-world schemas, programmable ops, SQL mirror, and snapshot hashes."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from tests.test_support.dorm import DormitoryHeadcount, Guest, Region, Room, immutable_unaccent

pytestmark = pytest.mark.unit


def test_managed_schema_validation_and_app_membership() -> None:
    app = pgm.MigrationApp(
        schemas=("core", "core", " desk "),
        tables=(Region, Guest),
        views=(DormitoryHeadcount,),
        routines=(immutable_unaccent,),
        extensions=("pg_trgm", "unaccent", "pg_trgm"),
        migrations_dir="custom_migs",
    )
    assert app.schemas == ("core", "desk")
    assert app.migrations_path == Path("custom_migs")
    assert app.extensions == ("pg_trgm", "unaccent")

    with pytest.raises(ValueError, match="at least one explicit schema"):
        pgm.MigrationApp(schemas=(), tables=())
    with pytest.raises(ValueError, match="non-empty"):
        pgm.MigrationApp(schemas=("  ",), tables=())
    with pytest.raises(ValueError, match="reserved"):
        pgm.MigrationApp(schemas=("_pgdorm",), tables=())
    with pytest.raises(ValueError, match=r"must be listed in MigrationApp\.schemas"):
        pgm.MigrationApp(schemas=("core",), tables=(), schema="ops")
    with pytest.raises(pgm.MigrationError, match="Table ops"):
        pgm.MigrationApp(schemas=("core",), tables=(Room,))
    with pytest.raises(pgm.MigrationError, match="View desk"):
        pgm.MigrationApp(schemas=("core",), tables=(), views=(DormitoryHeadcount,))
    with pytest.raises(pgm.MigrationError, match="Function desk"):
        pgm.MigrationApp(schemas=("core",), tables=(), routines=(immutable_unaccent,))


def test_audit_cross_boundary_fk_blockers() -> None:
    room_snap = pgm.snapshot_from_tables(Room, schema="ops")
    outward = pgm.CrossBoundaryFk(
        constraint_name="fk_room_dorm",
        source_schema="ops",
        source_table="room",
        target_schema="core",
        target_table="dormitory",
        direction="outward",
    )
    inward = pgm.CrossBoundaryFk(
        constraint_name="fk_ext_in",
        source_schema="billing",
        source_table="invoice",
        target_schema="ops",
        target_table="room",
        direction="inward",
    )
    report = pgm.analyze_onboarding(
        room_snap,
        pgm.CatalogExtras(cross_boundary_fks=(outward, inward)),
    )
    assert not report.migratable
    assert {f.code for f in report.blockers} >= {
        "CROSS_SCHEMA_FK_OUTWARD",
        "CROSS_SCHEMA_FK_INWARD",
    }


def test_programmable_ops_diff_replay_compile_and_render() -> None:
    fn1 = pgm.FunctionSnapshot(
        schema="app",
        name="add_one",
        identity_args="integer",
        definition=(
            "CREATE OR REPLACE FUNCTION app.add_one(x integer) RETURNS integer "
            "LANGUAGE sql AS $$ SELECT x + 1 $$;"
        ),
    )
    fn2 = pgm.FunctionSnapshot(
        schema="public",
        name="ping",
        identity_args="",
        definition=(
            "CREATE OR REPLACE FUNCTION public.ping() RETURNS integer "
            "LANGUAGE sql AS $$ SELECT 1 $$;"
        ),
    )
    v1 = pgm.ViewSnapshot(schema="app", name="v_active", definition="SELECT 1 AS n")
    v2 = pgm.ViewSnapshot(
        schema="public",
        name="v_full",
        definition="CREATE OR REPLACE VIEW public.v_full AS SELECT 2 AS n",
    )
    mv1 = pgm.ViewSnapshot(
        schema="app", name="mv_stats", materialized=True, definition="SELECT 1 AS c"
    )
    mv2 = pgm.ViewSnapshot(
        schema="public",
        name="mv_full",
        materialized=True,
        definition="CREATE MATERIALIZED VIEW public.mv_full AS SELECT 2 AS c",
    )
    tr1 = pgm.TriggerSnapshot(
        schema="app",
        table="item",
        name="trg_item",
        definition=(
            "CREATE TRIGGER trg_item BEFORE INSERT ON app.item "
            "FOR EACH ROW EXECUTE FUNCTION app.add_one()"
        ),
    )
    seq1 = pgm.SequenceSnapshot(schema="app", name="item_seq", data_type="bigint")
    en1 = pgm.EnumSnapshot(schema="app", name="status", labels=("a", "b"))

    base = pgm.SchemaSnapshot(schema="app", tables={})
    target = pgm.SchemaSnapshot(
        schema="app",
        tables={},
        functions=(fn1, fn2),
        views=(v1, v2, mv1, mv2),
        triggers=(tr1,),
        sequences=(seq1,),
        enums=(en1,),
    )
    rt = pgm.SchemaSnapshot.from_dict(target.to_dict())
    assert rt.canonical_hash() == target.canonical_hash()
    assert rt.canonical_hash() != base.canonical_hash()
    assert len(rt.canonical_hash()) == 64

    ops_create = pgm.diff_snapshots(base, target)
    assert len(ops_create) == 7
    assert (
        pgm.apply_ops(base, ops_create).canonical_hash()
        == pgm.SchemaSnapshot(
            schema="app",
            tables={},
            functions=(fn1, fn2),
            views=(v1, v2, mv1, mv2),
            triggers=(tr1,),
        ).canonical_hash()
    )
    plan_create = pgm.compile_plan(
        ops_create,
        schema="app",
        title="init_objects",
        current_snapshot=base,
        target_snapshot=target,
    )
    assert plan_create.before_snapshot_hash == base.canonical_hash()
    assert plan_create.after_snapshot_hash == target.canonical_hash()
    rendered = pgm.render_python_migration(plan_create)
    assert "before_snapshot_hash=" in rendered
    assert "after_snapshot_hash=" in rendered
    assert "CreateOrReplaceFunction(" in rendered
    assert "CreateMaterializedView(" in rendered

    assert pgm.diff_snapshots(target, target) == ()

    v1_mat = pgm.ViewSnapshot(
        schema="app", name="v_active", materialized=True, definition="SELECT 9 AS n"
    )
    mv1_new = pgm.ViewSnapshot(
        schema="app", name="mv_stats", materialized=True, definition="SELECT 99 AS c"
    )
    fn1_new = pgm.FunctionSnapshot(
        schema="app",
        name="add_one",
        identity_args="integer",
        definition=(
            "CREATE OR REPLACE FUNCTION app.add_one(x integer) RETURNS integer "
            "LANGUAGE sql AS $$ SELECT x + 2 $$;"
        ),
    )
    tr1_new = pgm.TriggerSnapshot(
        schema="app",
        table="item",
        name="trg_item",
        definition=(
            "CREATE TRIGGER trg_item AFTER INSERT ON app.item "
            "FOR EACH ROW EXECUTE FUNCTION app.add_one()"
        ),
    )
    modified = pgm.SchemaSnapshot(
        schema="app",
        tables={},
        functions=(fn1_new,),
        views=(v1_mat, mv1_new),
        triggers=(tr1_new,),
    )
    ops_mod = pgm.diff_snapshots(target, modified)
    kinds = {op.op_kind for op in ops_mod}
    assert {
        "drop_function",
        "create_or_replace_function",
        "drop_view",
        "drop_materialized_view",
        "create_materialized_view",
        "create_or_replace_trigger",
    } <= kinds
    assert set(pgm.apply_ops(target, ops_mod).views) == set(modified.views)
    assert pgm.compile_plan(ops_mod, schema="app", title="mod_objects").has_destructive

    direct_ops = (
        pgm.CreateOrReplaceFunction(
            schema="app",
            name="f_direct",
            definition=(
                "CREATE OR REPLACE FUNCTION app.f_direct() RETURNS int "
                "LANGUAGE sql AS $$ SELECT 1 $$;"
            ),
        ),
        pgm.DropFunction(schema="app", name="f_direct", identity_args="integer, text"),
        pgm.CreateOrReplaceView(schema="app", name="v_direct", definition="SELECT 1"),
        pgm.CreateMaterializedView(schema="app", name="mv_direct", definition="SELECT 1"),
        pgm.CreateOrReplaceTrigger(
            schema="app", table="item", name="tr_direct", definition="CREATE TRIGGER t;;"
        ),
    )
    assert all(op.body_sha256 for op in direct_ops if not isinstance(op, pgm.DropFunction))
    assert pgm.compile_plan(direct_ops, schema="app", title="direct").steps

    for bad_op in (
        pgm.CreateOrReplaceFunction(schema="app", name="bad_fn", definition="DELETE FROM app.item"),
        pgm.CreateOrReplaceFunction(
            schema="app",
            name="multi_fn",
            definition=(
                "CREATE OR REPLACE FUNCTION app.f() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$; "
                "DELETE FROM app.item"
            ),
        ),
        pgm.CreateOrReplaceView(schema="app", name="bad_v", definition="DELETE FROM app.item"),
        pgm.CreateMaterializedView(
            schema="app", name="bad_mv", definition="SELECT 1; DROP TABLE x"
        ),
        pgm.CreateOrReplaceTrigger(
            schema="app", table="item", name="bad_tr", definition="DROP TABLE x"
        ),
    ):
        with pytest.raises(ValueError, match=r"DDL|SQL"):
            pgm.compile_plan((bad_op,), schema="app", title="bad_prog")

    safe_path = pgm.object_mirror_path(
        "/tmp/mig", schema="app", kind="views", name="../../../../escaped_view"
    )
    assert safe_path.resolve().is_relative_to(Path("/tmp/mig/objects").resolve())

    ops_drop = pgm.diff_snapshots(modified, base)
    assert pgm.apply_ops(modified, ops_drop).functions == ()
    assert pgm.apply_ops(modified, ops_drop).views == ()
    assert pgm.apply_ops(modified, ops_drop).triggers == ()
    assert pgm.compile_plan(ops_drop, schema="app", title="drop_objects").has_destructive


def test_legacy_routines_body_sha256_noop(tmp_path: Path) -> None:
    sql_file = tmp_path / "routines.sql"
    sql_file.write_text(
        "CREATE OR REPLACE FUNCTION public.ok() RETURNS INT LANGUAGE SQL AS $$ SELECT 1 $$;"
    )
    legacy = pgm.legacy_routines(sql_file)
    app = pgm.MigrationApp(schemas=("public",), tables=(), routines=(legacy,))

    desired = pgm.snapshot_from_tables(*app.tables, schema="public", routines=app.routines)
    empty = pgm.SchemaSnapshot(schema="public", tables={})
    ops1 = pgm.diff_snapshots(empty, desired)
    assert len(ops1) == 1
    assert isinstance(ops1[0], pgm.CreateOrReplaceFunction)
    assert pgm.diff_snapshots(desired, desired) == ()


def test_object_mirror_sync_and_check(tmp_path: Path) -> None:
    snap = pgm.SchemaSnapshot(
        schema="app",
        tables={},
        functions=(
            pgm.FunctionSnapshot(
                schema="app",
                name="calc",
                identity_args="integer",
                definition=(
                    "CREATE OR REPLACE FUNCTION app.calc(x int) RETURNS int "
                    "LANGUAGE sql AS $$ SELECT x $$"
                ),
            ),
            pgm.FunctionSnapshot(
                schema="app",
                name="calc",
                identity_args="text",
                definition=(
                    "CREATE OR REPLACE FUNCTION app.calc(x text) RETURNS text "
                    "LANGUAGE sql AS $$ SELECT x $$;"
                ),
            ),
        ),
        views=(
            pgm.ViewSnapshot(schema="app", name="v_one", definition="SELECT 1;"),
            pgm.ViewSnapshot(schema="app", name="mv_one", materialized=True, definition="SELECT 2"),
        ),
        triggers=(
            pgm.TriggerSnapshot(
                schema="app",
                table="item",
                name="trg_one",
                definition="CREATE TRIGGER trg_one ON app.item;",
            ),
        ),
    )
    pre = pgm.check_object_mirror(snap, tmp_path)
    assert not pre.in_sync
    assert all(d.kind == "missing" for d in pre.drifts)

    res1 = pgm.sync_object_mirror(snap, tmp_path)
    assert len(res1.written) == 5
    assert res1.unchanged == ()
    assert pgm.check_object_mirror(snap, tmp_path).in_sync

    res2 = pgm.sync_object_mirror(snap, tmp_path)
    assert res2.written == ()
    assert len(res2.unchanged) == 5

    res1.written[0].write_text("SELECT 999;\n", encoding="utf-8")
    stale = tmp_path / "objects" / "app" / "views" / "stale__00000000.sql"
    stale.write_text("SELECT 0;\n", encoding="utf-8")
    chk = pgm.check_object_mirror(snap, tmp_path)
    assert {d.kind for d in chk.drifts} == {"modified", "extra"}

    res_no_prune = pgm.sync_object_mirror(snap, tmp_path, prune=False)
    assert res_no_prune.removed == ()
    assert stale.exists()
    res_prune = pgm.sync_object_mirror(snap, tmp_path, prune=True)
    assert stale in res_prune.removed
    assert not stale.exists()


def test_scaffold_models_emits_required_extensions() -> None:
    snap = pgm.SchemaSnapshot(schema="app", tables={})
    res = pgm.scaffold_models(snap, required_extensions=("unaccent", "pg_trgm"))
    assert res.extensions == ("pg_trgm", "unaccent")
    assert "extensions=('pg_trgm', 'unaccent')" in res.code
    assert "schemas=('app',)" in res.code
