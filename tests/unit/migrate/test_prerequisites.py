from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import auto_pk_ident


def test_timestamp_public_id_and_declarative_defaults_in_snapshot() -> None:
    class EventLog(pgd.Table, schema="public"):
        event_log_id: pgd.Col[int] = pgd.pk()
        public_id: pgd.Col[UUID] = pgd.public_id(version=4)
        token: pgd.Col[UUID] = pgd.col(default=pgd.uuidv4(client_generated=True))
        weird: pgd.Col[str] = pgd.col(server_managed=True)
        happened_at: pgd.Col[pgd.types.Timestamp] = pgd.col()
        event_day: pgd.Col[date] = pgd.col(default=pgd.fn.current_date())
        active: pgd.Col[bool] = pgd.col(default=True)
        retries: pgd.Col[int] = pgd.col(default=0)
        ratio: pgd.Col[float] = pgd.col(default=1.5)
        amount: pgd.Col[Decimal] = pgd.col(default=Decimal("0.00"))
        label: pgd.Col[str] = pgd.col(default="it's ok")
        inactive: pgd.Col[bool] = pgd.col(default=False)
        tags: pgd.Col[list[str]] = pgd.col(default=[])
        preset_tags: pgd.Col[list[str]] = pgd.col(default=["a"])
        kind: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type="event_kind_enum")]] = pgd.col()

    snap = pgdm.snapshot_from_tables(EventLog, schema="app")
    cols = snap.tables["event_log"].column_map()
    assert cols["event_log_id"].identity is True
    assert cols["public_id"].default_sql == "gen_random_uuid()"
    assert cols["public_id"].server_managed is True
    assert cols["weird"].server_managed is True
    assert cols["happened_at"].pg_type == "timestamp without time zone"
    assert cols["event_day"].default_sql == "CURRENT_DATE"
    assert cols["active"].default_sql == "true"
    assert cols["inactive"].default_sql == "false"
    assert cols["retries"].default_sql == "0"
    assert cols["ratio"].default_sql == "1.5"
    assert cols["amount"].default_sql == "0.00"
    assert cols["label"].default_sql == "'it''s ok'"
    assert cols["tags"].default_sql == "'{}'"
    # Non-empty list default on PG array falls back to Python-only default (no SQL DEFAULT)
    assert cols["preset_tags"].default_sql is None
    assert cols["kind"].pg_type == "event_kind_enum"

    # Runtime instantiation populates bare scalar defaults and gives fresh mutable copies.
    row1 = EventLog(weird="x", happened_at=datetime(2026, 1, 1, 12, 0), kind="click")
    row2 = EventLog(weird="x", happened_at=datetime(2026, 1, 1, 12, 0), kind="click")
    assert isinstance(row1.token, UUID)
    assert row1.kind == "click"
    assert row1.active is True
    assert row1.tags == []
    assert row1.tags is not row2.tags

    # server_managed=True column ignores live default drift in diff_snapshots.
    cur_tbl = snap.tables["event_log"]
    cur = pgdm.SchemaSnapshot(
        schema="app",
        tables={
            "event_log": replace(
                cur_tbl,
                columns=tuple(
                    replace(c, default_sql="gen_random_uuid()::text", server_managed=False)
                    if c.name == "weird"
                    else c
                    for c in cur_tbl.columns
                ),
            )
        },
    )
    assert pgdm.diff_snapshots(cur, snap) == ()


def test_server_managed_and_scalar_default_validation() -> None:
    with pytest.raises(ValueError, match="finite Decimal"):

        class BadDec(pgd.Table, schema="public"):
            bad_dec_id: pgd.Col[int] = pgd.pk()
            x: pgd.Col[Decimal] = pgd.col(default=Decimal("NaN"))

    with pytest.raises(ValueError, match="finite float"):

        class BadFlt(pgd.Table, schema="public"):
            bad_flt_id: pgd.Col[int] = pgd.pk()
            x: pgd.Col[float] = pgd.col(default=float("inf"))


def test_add_primary_key_and_unmanaged_index() -> None:
    expected_pk = auto_pk_ident("demo_item", ("demo_item_id",))
    pk_op = pgdm.AddPrimaryKey(table="demo_item", name=expected_pk, columns=("demo_item_id",))
    pk_op_str = pgdm.AddPrimaryKey(table="demo_item", name="pk_custom", columns=("demo_item_id",))

    plan = pgdm.compile_plan((pk_op, pk_op_str), schema="app")
    sqls = [s.sql for s in plan.steps]
    assert sqls == [
        f"ALTER TABLE app.demo_item\n  ADD CONSTRAINT {expected_pk} PRIMARY KEY (demo_item_id)",
        "ALTER TABLE app.demo_item\n  ADD CONSTRAINT pk_custom PRIMARY KEY (demo_item_id)",
    ]
    rendered = pgdm.render_python_migration(plan, var_name="M_TEST")
    assert "pgdm.AddPrimaryKey(" in rendered

    # Legacy snapshots carrying `unmanaged_indexes` deserialize cleanly; empty
    # `preserved_constraints` is omitted from sparse `to_dict()` payloads.
    cur_tbl = pgdm.TableSnapshot(
        name="demo_item",
        columns=(
            pgdm.ColumnSnapshot(
                name="demo_item_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
            ),
        ),
    )
    raw_legacy = {
        **cur_tbl.to_dict(),
        "unmanaged_indexes": [
            {
                "name": "idx_demo_tags_gin",
                "access_method": "gin",
                "indexdef": "CREATE INDEX idx_demo_tags_gin ON app.demo_item USING gin (tags)",
                "reason": "non_btree:gin",
            }
        ],
    }
    assert "unmanaged_indexes" not in cur_tbl.to_dict()
    assert "preserved_constraints" not in cur_tbl.to_dict()
    roundtrip = pgdm.TableSnapshot.from_dict(raw_legacy)
    assert roundtrip == cur_tbl

    des_tbl = pgdm.TableSnapshot(
        name="demo_item",
        columns=(
            pgdm.ColumnSnapshot(
                name="demo_item_id",
                pg_type="bigint",
                primary_key=True,
                identity=True,
            ),
        ),
    )
    ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="app", tables={"demo_item": cur_tbl}),
        pgdm.SchemaSnapshot(schema="app", tables={"demo_item": des_tbl}),
    )
    assert ops == ()
