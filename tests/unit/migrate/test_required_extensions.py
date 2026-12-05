from datetime import date

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.model import required_extensions


class ReqRoom(pg.Table, schema="public"):
    req_room_id: pg.Col[int] = pg.pk()


class ReqStay(pg.Table, schema="public"):
    req_room_id: pg.Col[int] = pg.fk(ReqRoom.req_room_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.req_room_id, cls.during),)


class ReqWindow(pg.Table, schema="public"):
    req_window_id: pg.Col[int] = pg.pk()
    during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.during),)


def test_scalar_without_overlaps_key_needs_btree_gist_range_only_does_not() -> None:
    assert required_extensions((ReqRoom, ReqStay)) == ("btree_gist",)
    assert required_extensions((ReqRoom, ReqWindow)) == ()
    assert pgm.snapshot_from_tables(ReqRoom, ReqStay, schema="s").extensions == ("btree_gist",)


def test_diff_creates_missing_extensions_first_and_never_drops_them() -> None:
    desired = pgm.snapshot_from_tables(ReqRoom, ReqStay, schema="s")
    empty = pgm.SchemaSnapshot(schema="s", tables={})
    ops = pgm.diff_snapshots(empty, desired)
    assert ops[0] == pgm.CreateExtension(name="btree_gist")
    assert [op.op_kind for op in ops].count("create_extension") == 1

    live = pgm.apply_ops(empty, ops)
    assert live.extensions == ("btree_gist",)
    assert pgm.diff_snapshots(live, desired) == ()
    # Extra live extensions are shared database state: neither dropped nor reported.
    extra = pgm.SchemaSnapshot(schema="s", tables=live.tables, extensions=("btree_gist", "plpgsql"))
    assert pgm.diff_snapshots(extra, desired) == ()


def test_missing_extension_is_reported_as_drift() -> None:
    recorded = pgm.snapshot_from_tables(ReqRoom, ReqStay, schema="s")
    live = pgm.SchemaSnapshot(schema="s", tables=recorded.tables)
    report = pgm.detect_drift(recorded, live)
    assert [item.kind for item in report.items] == ["create_extension"]
    extra = pgm.SchemaSnapshot(schema="s", tables=recorded.tables, extensions=("btree_gist", "x"))
    assert pgm.detect_drift(recorded, extra).in_sync


def test_extensions_round_trip_and_survive_table_ops() -> None:
    snap = pgm.snapshot_from_tables(ReqRoom, ReqStay, schema="s")
    assert pgm.SchemaSnapshot.from_dict(snap.to_dict()).extensions == ("btree_gist",)
    assert pgm.SchemaSnapshot.from_dict({"schema": "s", "tables": {}}).extensions == ()
    dropped = pgm.apply_ops(snap, (pgm.DropTable(table="req_stay"),))
    assert dropped.extensions == ("btree_gist",)


def test_create_extension_compiles_and_renders() -> None:
    plan = pgm.compile_plan((pgm.CreateExtension(name="btree_gist"),), schema="s")
    assert [s.sql for s in plan.steps] == [
        "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public"
    ]
    rendered = pgm.render_python_migration(plan)
    assert "pgm.CreateExtension(name='btree_gist', schema='public')" in rendered
