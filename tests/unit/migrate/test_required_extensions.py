from datetime import date

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.model import Extension, required_extensions
from tests.test_support.dorm import Region, Room, RoomAssignment
from tests.test_support.model_fixtures import PGVECTOR, PGVECTOR_ALT, VectorDoc


class ReqWindow(pg.Table, schema="public"):
    req_window_id: pg.Col[int] = pg.pk()
    span: pg.Col[pg.Range[date]] = pg.col()
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.span, cls.during),)


def test_scalar_without_overlaps_key_needs_btree_gist_range_only_does_not() -> None:
    assert required_extensions((Room, RoomAssignment)) == ("btree_gist",)
    assert required_extensions((Room, ReqWindow)) == ()
    assert pgm.snapshot_from_tables(Room, RoomAssignment, schema="s").extensions == ("btree_gist",)


def test_diff_creates_missing_extensions_first_and_never_drops_them() -> None:
    desired = pgm.snapshot_from_tables(RoomAssignment, schema="desk")
    empty_missing_schema = pgm.SchemaSnapshot(schema="desk", tables={})
    ops_with_schema = pgm.diff_snapshots(empty_missing_schema, desired)
    assert ops_with_schema[0] == pgm.CreateSchema(schema="desk")
    assert ops_with_schema[1] == pgm.CreateExtension(name="btree_gist")

    empty = pgm.SchemaSnapshot(schema="desk", schemas=("desk",), tables={})
    ops = pgm.diff_snapshots(empty, desired)
    assert ops[0] == pgm.CreateExtension(name="btree_gist")
    assert [op.op_kind for op in ops].count("create_extension") == 1

    assert pgm.diff_snapshots(desired, desired) == ()
    # Extra live extensions are shared database state: neither dropped nor reported.
    extra = pgm.SchemaSnapshot(
        schema="desk",
        schemas=("desk",),
        tables=desired.tables,
        extensions=("btree_gist", "plpgsql"),
    )
    assert pgm.diff_snapshots(extra, desired) == ()


def test_missing_extension_is_reported_as_drift() -> None:
    recorded = pgm.snapshot_from_tables(Room, RoomAssignment, schema="s")
    live = pgm.SchemaSnapshot(schema="s", tables=recorded.tables)
    report = pgm.detect_drift(recorded, live)
    assert [item.kind for item in report.items] == ["create_extension"]
    extra = pgm.SchemaSnapshot(schema="s", tables=recorded.tables, extensions=("btree_gist", "x"))
    assert pgm.detect_drift(recorded, extra).in_sync


def test_extensions_round_trip() -> None:
    snap = pgm.snapshot_from_tables(Room, RoomAssignment, schema="s")
    assert pgm.SchemaSnapshot.from_dict(snap.to_dict()).extensions == ("btree_gist",)
    assert pgm.SchemaSnapshot.from_dict({"schema": "s", "tables": {}}).extensions == ()


def test_create_extension_compiles_and_renders() -> None:
    plan = pgm.compile_plan((pgm.CreateExtension(name="btree_gist"),), schema="s")
    assert [s.sql for s in plan.steps] == [
        "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    ]
    rendered = pgm.render_python_migration(plan)
    assert 'pgm.CreateExtension(name="btree_gist", schema="public")' in rendered


def test_registry_and_migration_app_extensions_and_custom_extension_schema() -> None:
    ext_custom = Extension("pg_trgm", schema="ext_tools")
    reg = pg.Registry(Region, extensions=(ext_custom, "unaccent"))
    snap = pgm.snapshot_from_tables(reg, schema="core")
    assert snap.extensions == ("pg_trgm", "unaccent")

    app = pgm.MigrationApp(reg, extensions=(PGVECTOR,))
    assert app.extensions == ("pg_trgm", "unaccent", "vector")
    source = app._schema_source()
    assert isinstance(source, pg.Registry)
    assert {e.name for e in source.extensions} == {"pg_trgm", "unaccent", "vector"}

    # Conflicting Extension definitions raise SchemaLintError.
    with pytest.raises(pg.SchemaLintError, match=r"Conflicting pg\.Extension"):
        pgm.snapshot_from_tables(VectorDoc, schema="ext", extensions=(PGVECTOR_ALT,))

    # Custom extension schema emits CreateSchema -> CreateExtension -> CreateTable.
    cur = pgm.SchemaSnapshot(schema="core", schemas=(), tables={})
    des = pgm.SchemaSnapshot(
        schema="core",
        schemas=("core", "ext_tools"),
        tables=snap.tables,
        extensions=("pg_trgm",),
    )
    ops = pgm.diff_snapshots(cur, des, extension_schemas={"pg_trgm": "ext_tools"})
    assert ops.index(pgm.CreateSchema(schema="ext_tools")) < ops.index(
        pgm.CreateExtension(name="pg_trgm", schema="ext_tools")
    )
    assert ops.index(pgm.CreateExtension(name="pg_trgm", schema="ext_tools")) < next(
        i for i, op in enumerate(ops) if isinstance(op, pgm.CreateTable)
    )
    plan = pgm.compile_plan(ops, schema="core")
    assert any(
        s.sql == "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA ext_tools" for s in plan.steps
    )
