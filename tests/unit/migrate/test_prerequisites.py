from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.model import auto_pk_ident


def test_timestamp_and_declarative_defaults_in_snapshot() -> None:
    from datetime import date
    from uuid import UUID

    class EventLog(pg.Table, schema="public"):
        event_log_id: pg.Col[UUID] = pg.pk(default=pg.uuidv4())
        happened_at: pg.Col[pg.Timestamp] = pg.col()
        event_day: pg.Col[date] = pg.col(default=pg.current_date())
        active: pg.Col[bool] = pg.col(default=True)
        retries: pg.Col[int] = pg.col(default=0)
        ratio: pg.Col[float] = pg.col(default=1.5)
        amount: pg.Col[Decimal] = pg.col(default=Decimal("0.00"))
        label: pg.Col[str] = pg.col(default="it's ok")
        inactive: pg.Col[bool] = pg.col(default=False)
        meta: pg.Col[pg.Jsonb[pg.JsonValue]] = pg.col(default={})
        items: pg.Col[pg.Jsonb[pg.JsonValue]] = pg.col(default=[])
        tags: pg.Col[list[str]] = pg.col(default=[])
        kind: pg.Col[Annotated[str, pg.CustomType(pg_type="event_kind_enum")]] = pg.col()

    snap = pgm.snapshot_from_tables(EventLog, schema="app")
    cols = snap.tables["event_log"].column_map()
    assert cols["event_log_id"].default_sql == "gen_random_uuid()"
    assert cols["happened_at"].pg_type == "timestamp without time zone"
    assert cols["event_day"].default_sql == "CURRENT_DATE"
    assert cols["active"].default_sql == "true"
    assert cols["inactive"].default_sql == "false"
    assert cols["retries"].default_sql == "0"
    assert cols["ratio"].default_sql == "1.5"
    assert cols["amount"].default_sql == "0.00"
    assert cols["label"].default_sql == "'it''s ok'"
    assert cols["meta"].default_sql == "'{}'"
    assert cols["items"].default_sql == "'[]'"
    assert cols["tags"].default_sql == "'{}'"
    assert cols["kind"].pg_type == "event_kind_enum"

    # Runtime instantiation populates bare scalar defaults and gives fresh mutable copies.
    row1 = EventLog(happened_at=datetime(2026, 1, 1, 12, 0), kind="click")
    row2 = EventLog(happened_at=datetime(2026, 1, 1, 12, 0), kind="click")
    assert row1.kind == "click"
    assert row1.active is True
    assert row1.meta == {}
    assert row1.meta is not row2.meta
    assert row1.tags == []
    assert row1.tags is not row2.tags


def test_pk_and_scalar_default_validation() -> None:
    from uuid import UUID

    class BindLegacy(pg.Table, schema="public"):
        bind_legacy_id: pg.Col[int] = pg.pk(server_managed=True)
        token: pg.Col[UUID] = pg.col(default=pg.uuidv4(client_generated=True))
        weird: pg.Col[str] = pg.col(server_managed=True)

    row = BindLegacy(bind_legacy_id=1, weird="x")
    assert isinstance(row.token, UUID)
    des = pgm.snapshot_from_tables(BindLegacy, schema="app")
    assert des.tables["bind_legacy"].column_map()["bind_legacy_id"].server_managed is True
    cur_tbl = des.tables["bind_legacy"]
    cur = pgm.SchemaSnapshot(
        schema="app",
        tables={
            "bind_legacy": pgm.TableSnapshot(
                name="bind_legacy",
                columns=tuple(
                    pgm.ColumnSnapshot(
                        name=c.name,
                        pg_type=c.pg_type,
                        nullable=c.nullable,
                        primary_key=c.primary_key,
                        default_sql="nextval('bind_legacy_id_seq'::regclass)"
                        if c.name == "bind_legacy_id"
                        else c.default_sql,
                    )
                    for c in cur_tbl.columns
                ),
                primary_key_columns=("bind_legacy_id",),
            )
        },
    )
    assert pgm.diff_snapshots(cur, des) == ()

    with pytest.raises(ValueError, match="finite Decimal"):

        class BadDec(pg.Table, schema="public"):
            bad_dec_id: pg.Col[int] = pg.pk()
            x: pg.Col[Decimal] = pg.col(default=Decimal("NaN"))

    with pytest.raises(ValueError, match="finite float"):

        class BadFlt(pg.Table, schema="public"):
            bad_flt_id: pg.Col[int] = pg.pk()
            x: pg.Col[float] = pg.col(default=float("inf"))

    with pytest.raises(pg.SchemaLintError, match=r"pg\.pk"):
        pg.pk(default=pg.current_date())

    bad: Any = 42
    with pytest.raises(pg.SchemaLintError, match=r"pg\.pk"):
        pg.pk(default=bad)

    # Non-empty list default on PG array falls back to Python-only default (no SQL DEFAULT)
    class ArrDef(pg.Table, schema="public"):
        arr_def_id: pg.Col[int] = pg.pk()
        tags: pg.Col[list[str]] = pg.col(default=["a"])

    assert (
        pgm.snapshot_from_tables(ArrDef, schema="app")
        .tables["arr_def"]
        .column_map()["tags"]
        .default_sql
        is None
    )

    # Legacy SERIAL PK migrates to identity by default; kept server defaults use server_managed=True
    legacy = pgm.SchemaSnapshot(
        schema="public",
        tables={
            "widget": pgm.TableSnapshot(
                name="widget",
                columns=(
                    pgm.ColumnSnapshot(
                        name="widget_id",
                        pg_type="bigint",
                        primary_key=True,
                        default_sql="nextval('widget_id_seq'::regclass)",
                    ),
                    pgm.ColumnSnapshot(name="meta", pg_type="jsonb", default_sql="'{}'::jsonb"),
                    pgm.ColumnSnapshot(name="arr", pg_type="jsonb", default_sql="'[]'::jsonb"),
                    pgm.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="'{}'::text[]"),
                ),
                primary_key_columns=("widget_id",),
            )
        },
    )
    code = pgm.scaffold_models(legacy).code
    assert "pg.pk(default=pg.identity())" in code
    assert "default={}" in code
    assert "default=[]" in code
    kept = pgm.scaffold_models(
        legacy,
        adoption=pgm.AdoptionMap(
            tables={"widget": pgm.TableMapping(target="widget", migrate_serial_to_identity=False)}
        ),
    ).code
    assert "pg.pk(server_managed=True)" in kept


def test_add_primary_key_restart_identity_unmanaged_index_and_serial_to_identity() -> None:
    class DemoItem(pg.Table, schema="public"):
        demo_item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col()

    expected_pk = auto_pk_ident("demo_item", ("demo_item_id",))
    pk_op = pgm.AddPrimaryKey(table="demo_item", name=expected_pk, columns=("demo_item_id",))
    pk_op_str = pgm.AddPrimaryKey(table="demo_item", name="pk_custom", columns=("demo_item_id",))
    rst_op = pgm.RestartIdentity(table="demo_item", column="demo_item_id", start_with=42)
    rst_op_str = pgm.RestartIdentity(table="demo_item", column="demo_item_id", start_with=7)

    plan = pgm.compile_plan((pk_op, pk_op_str, rst_op, rst_op_str), schema="app")
    sqls = [s.sql for s in plan.steps]
    assert sqls == [
        f"ALTER TABLE app.demo_item\n  ADD CONSTRAINT {expected_pk} PRIMARY KEY (demo_item_id)",
        "ALTER TABLE app.demo_item\n  ADD CONSTRAINT pk_custom PRIMARY KEY (demo_item_id)",
        "ALTER TABLE app.demo_item\n  ALTER COLUMN demo_item_id RESTART WITH 42",
        "ALTER TABLE app.demo_item\n  ALTER COLUMN demo_item_id RESTART WITH 7",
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
