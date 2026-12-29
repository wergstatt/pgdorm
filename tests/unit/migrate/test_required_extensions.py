from datetime import date

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import Extension, required_extensions
from tests.test_support.dorm import Region, Room, RoomAssignment
from tests.test_support.model_fixtures import PGVECTOR, PGVECTOR_ALT, VectorDoc


class ReqWindow(pgd.Table, schema="public"):
    req_window_id: pgd.Col[int] = pgd.pk()
    span: pgd.Col[pgd.types.Range[date]] = pgd.col()
    during: pgd.Col[pgd.types.Range[date]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.span, cls.during),)


def test_scalar_without_overlaps_key_needs_btree_gist_range_only_does_not() -> None:
    assert required_extensions((Room, RoomAssignment)) == ("btree_gist",)
    assert required_extensions((Room, ReqWindow)) == ()
    assert pgdm.snapshot_from_tables(Room, RoomAssignment, schema="s").extensions == ("btree_gist",)


def test_diff_creates_missing_extensions_first_and_never_drops_them() -> None:
    desired = pgdm.snapshot_from_tables(RoomAssignment, schema="desk")
    empty_missing_schema = pgdm.SchemaSnapshot(schema="desk", tables={})
    ops_with_schema = pgdm.diff_snapshots(empty_missing_schema, desired)
    assert ops_with_schema[0] == pgdm.CreateSchema(schema="desk")
    assert ops_with_schema[1] == pgdm.CreateExtension(name="btree_gist")

    empty = pgdm.SchemaSnapshot(schema="desk", schemas=("desk",), tables={})
    ops = pgdm.diff_snapshots(empty, desired)
    assert ops[0] == pgdm.CreateExtension(name="btree_gist")
    assert [op.op_kind for op in ops].count("create_extension") == 1

    assert pgdm.diff_snapshots(desired, desired) == ()
    # Extra live extensions are shared database state: neither dropped nor reported.
    extra = pgdm.SchemaSnapshot(
        schema="desk",
        schemas=("desk",),
        tables=desired.tables,
        extensions=("btree_gist", "plpgsql"),
    )
    assert pgdm.diff_snapshots(extra, desired) == ()


def test_missing_extension_is_reported_as_drift() -> None:
    recorded = pgdm.snapshot_from_tables(Room, RoomAssignment, schema="s")
    live = pgdm.SchemaSnapshot(schema="s", tables=recorded.tables)
    report = pgdm.detect_drift(recorded, live)
    assert [item.kind for item in report.items] == ["create_extension"]
    extra = pgdm.SchemaSnapshot(schema="s", tables=recorded.tables, extensions=("btree_gist", "x"))
    assert pgdm.detect_drift(recorded, extra).in_sync


def test_extensions_round_trip() -> None:
    snap = pgdm.snapshot_from_tables(Room, RoomAssignment, schema="s")
    assert pgdm.SchemaSnapshot.from_dict(snap.to_dict()).extensions == ("btree_gist",)
    assert pgdm.SchemaSnapshot.from_dict({"schema": "s", "tables": {}}).extensions == ()


def test_create_extension_compiles_and_renders() -> None:
    plan = pgdm.compile_plan((pgdm.CreateExtension(name="btree_gist"),), schema="s")
    assert [s.sql for s in plan.steps] == [
        "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    ]
    rendered = pgdm.render_python_migration(plan)
    assert 'pgdm.CreateExtension(name="btree_gist", schema="public")' in rendered


def test_registry_and_migration_app_extensions_and_custom_extension_schema() -> None:
    ext_custom = Extension("pg_trgm", schema="ext_tools")
    reg = pgd.Registry(Region, extensions=(ext_custom, "unaccent"))
    snap = pgdm.snapshot_from_tables(reg, schema="core")
    assert snap.extensions == ("pg_trgm", "unaccent")

    app = pgdm.MigrationApp(reg, extensions=(PGVECTOR,))
    assert app.extensions == ("pg_trgm", "unaccent", "vector")
    source = app._schema_source()
    assert isinstance(source, pgd.Registry)
    assert {e.name for e in source.extensions} == {"pg_trgm", "unaccent", "vector"}

    # Conflicting Extension definitions raise SchemaLintError.
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Extension"):
        pgdm.snapshot_from_tables(VectorDoc, schema="ext", extensions=(PGVECTOR_ALT,))

    # Custom extension schema emits CreateSchema -> CreateExtension -> CreateTable.
    cur = pgdm.SchemaSnapshot(schema="core", schemas=(), tables={})
    des = pgdm.SchemaSnapshot(
        schema="core",
        schemas=("core", "ext_tools"),
        tables=snap.tables,
        extensions=("pg_trgm",),
    )
    ops = pgdm.diff_snapshots(cur, des, extension_schemas={"pg_trgm": "ext_tools"})
    assert ops.index(pgdm.CreateSchema(schema="ext_tools")) < ops.index(
        pgdm.CreateExtension(name="pg_trgm", schema="ext_tools")
    )
    assert ops.index(pgdm.CreateExtension(name="pg_trgm", schema="ext_tools")) < next(
        i for i, op in enumerate(ops) if isinstance(op, pgdm.CreateTable)
    )
    plan = pgdm.compile_plan(ops, schema="core")
    assert any(
        s.sql == "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA ext_tools" for s in plan.steps
    )
