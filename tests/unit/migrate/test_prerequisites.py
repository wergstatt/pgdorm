from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.model import auto_pk_ident


def test_timestamp_and_declarative_defaults_in_snapshot() -> None:
    class EventLog(pg.Table):
        event_log_id: pg.Col[int] = pg.pk(default=pg.default_expr("nextval('event_seq')"))
        happened_at: pg.Col[pg.Timestamp] = pg.col()
        active: pg.Col[bool] = pg.col(default=pg.default_literal(True))
        retries: pg.Col[int] = pg.col(default=pg.default_literal(0))
        ratio: pg.Col[float] = pg.col(default=pg.default_literal(1.5))
        amount: pg.Col[Decimal] = pg.col(default=pg.default_literal(Decimal("0.00")))
        label: pg.Col[str] = pg.col(default=pg.default_literal("it's ok"))
        inactive: pg.Col[bool] = pg.col(default=pg.default_literal(False))
        kind: pg.Col[Annotated[str, pg.CustomType(pg_type="event_kind_enum")]] = pg.col()

    snap = pgm.snapshot_from_tables(EventLog, schema="app")
    cols = snap.tables["event_log"].column_map()
    assert cols["event_log_id"].default_sql == "nextval('event_seq')"
    assert cols["happened_at"].pg_type == "timestamp without time zone"
    assert cols["active"].default_sql == "true"
    assert cols["inactive"].default_sql == "false"
    assert cols["retries"].default_sql == "0"
    assert cols["ratio"].default_sql == "1.5"
    assert cols["amount"].default_sql == "0.00"
    assert cols["label"].default_sql == "'it''s ok'"
    assert cols["kind"].pg_type == "event_kind_enum"

    # Runtime instantiation treats ServerDefault columns as server-managed (omitted mask).
    row = EventLog(happened_at=datetime(2026, 1, 1, 12, 0), kind="click")
    assert row.kind == "click"


def test_default_literal_and_expr_validation() -> None:
    with pytest.raises(ValueError, match="finite Decimal"):
        pg.default_literal(Decimal("NaN"))
    with pytest.raises(ValueError, match="finite float"):
        pg.default_literal(float("inf"))
    bad: Any = object()
    with pytest.raises(TypeError, match="Unsupported default_literal"):
        pg.default_literal(bad)
    with pytest.raises(ValueError, match="non-empty SQL expression"):
        pg.default_expr("   ")


def test_add_primary_key_restart_identity_unmanaged_index_and_serial_to_identity() -> None:
    class DemoItem(pg.Table):
        demo_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col()

    pk_op = pgm.add_primary_key(DemoItem, DemoItem.demo_item_id)
    pk_op_str = pgm.add_primary_key("demo_item", "demo_item_id", name="pk_custom")
    rst_op = pgm.restart_identity(DemoItem, DemoItem.demo_item_id, start_with=42)
    rst_op_str = pgm.restart_identity("demo_item", "demo_item_id", start_with=7)

    plan = pgm.compile_plan((pk_op, pk_op_str, rst_op, rst_op_str), schema="app")
    sqls = [s.sql for s in plan.steps]
    expected_pk = auto_pk_ident("demo_item", ("demo_item_id",))
    assert sqls == [
        f'ALTER TABLE "app"."demo_item" '
        f'ADD CONSTRAINT "{expected_pk}" PRIMARY KEY ("demo_item_id")',
        'ALTER TABLE "app"."demo_item" ADD CONSTRAINT "pk_custom" PRIMARY KEY ("demo_item_id")',
        'ALTER TABLE "app"."demo_item" ALTER COLUMN "demo_item_id" RESTART WITH 42',
        'ALTER TABLE "app"."demo_item" ALTER COLUMN "demo_item_id" RESTART WITH 7',
    ]
    rendered = pgm.render_python_migration(plan, var_name="M_TEST")
    assert "pgm.AddPrimaryKey(" in rendered
    assert "pgm.RestartIdentity(" in rendered

    # Unmanaged indexes serialize cleanly and are never dropped by diff_snapshots.
    unmanaged = pgm.UnmanagedIndexSnapshot(
        name="idx_demo_tags_gin",
        access_method="gin",
        indexdef="CREATE INDEX idx_demo_tags_gin ON app.demo_item USING gin (tags)",
        reason="non_btree:gin",
    )
    cur_tbl = pgm.TableSnapshot(
        name="demo_item",
        columns=(
            pgm.ColumnSnapshot(
                name="demo_item_id",
                pg_type="bigint",
                primary_key=True,
                identity=False,
                default_sql="nextval('demo_item_id_seq'::regclass)",
            ),
        ),
        unmanaged_indexes=(unmanaged,),
    )
    assert unmanaged.to_dict()["access_method"] == "gin"
    roundtrip = pgm.TableSnapshot.from_dict(cur_tbl.to_dict())
    assert roundtrip.unmanaged_indexes == (unmanaged,)

    des_tbl = pgm.TableSnapshot(
        name="demo_item",
        columns=(
            pgm.ColumnSnapshot(
                name="demo_item_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
            ),
        ),
    )
    ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="app", tables={"demo_item": cur_tbl}),
        pgm.SchemaSnapshot(schema="app", tables={"demo_item": des_tbl}),
    )
    # DropColumnDefault MUST precede AddColumnIdentity, and unmanaged GIN index is NOT dropped.
    assert [op.op_kind for op in ops] == ["drop_column_default", "add_column_identity"]
