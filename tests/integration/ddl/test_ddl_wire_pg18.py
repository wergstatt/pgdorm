from dataclasses import replace

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, RoomAvailability

pytestmark = pytest.mark.integration


async def test_unlogged_table_and_persistence_toggle_live_pg18(dorm_db: TestDB) -> None:
    pool = dorm_db
    schema = RoomAvailability.__pg_schema__
    assert schema is not None
    await pool.create_all(RoomAvailability)

    snap = await pgm.introspect_schema(pool, schema)
    assert snap.tables["room_availability"].unlogged is True
    assert snap.tables["room"].unlogged is False

    # Toggle UNLOGGED -> LOGGED via diff_snapshots + execute_plan
    logged_tbl = replace(snap.tables["room_availability"], unlogged=False)
    des_logged = replace(snap, tables={**snap.tables, "room_availability": logged_tbl})
    ops_logged = [
        op for op in pgm.diff_snapshots(snap, des_logged) if op.op_kind == "set_table_persistence"
    ]
    await pgm.apply_ddl(pool, *ops_logged, schema=schema)
    snap_logged = await pgm.introspect_schema(pool, schema)
    assert snap_logged.tables["room_availability"].unlogged is False

    # Toggle LOGGED -> UNLOGGED
    ops_unlogged = [
        op for op in pgm.diff_snapshots(snap_logged, snap) if op.op_kind == "set_table_persistence"
    ]
    await pgm.apply_ddl(pool, *ops_unlogged, schema=schema)
    snap_back = await pgm.introspect_schema(pool, schema)
    assert snap_back.tables["room_availability"].unlogged is True


async def test_model_comments_roundtrip_live_pg18(dorm_db: TestDB) -> None:
    pool = dorm_db
    schema = Guest.__pg_schema__
    assert schema is not None

    des = pgm.snapshot_from_tables(Guest, schema=schema, schema_comment="Live PG18 test schema.")
    cur = await pgm.introspect_schema(pool, schema)
    ops = [
        op
        for op in pgm.diff_snapshots(cur, des)
        if op.op_kind == "set_comment" and (op.target_table in (None, "guest"))
    ]
    assert len(ops) == 3  # schema + Guest table + Guest.email column

    await pgm.apply_ddl(pool, *ops, schema=schema)

    after = await pgm.introspect_schema(pool, schema)
    assert after.schema_comment == "Live PG18 test schema."
    assert after.tables["guest"].comment == Guest.__pg_comment__
    assert after.tables["guest"].column_map()["email"].comment == (
        Guest.__pg_columns__["email"].comment
    )


async def test_non_btree_and_expression_index_live_pg18(dorm_db: TestDB) -> None:
    pool = dorm_db
    schema = Guest.__pg_schema__
    assert schema is not None

    gin_idx = pgm.IndexSnapshot(
        name="ix_guest_prefs_gin",
        columns=("preferences",),
        using="gin",
        opclass="jsonb_path_ops",
    )
    expr_idx = pgm.IndexSnapshot(
        name="ix_guest_lower_email",
        columns=("expr_lower_email",),
        using="btree",
        exprs=("lower(email)",),
    )
    await pgm.apply_ddl(
        pool,
        pgm.CreateIndex(table="guest", index=gin_idx),
        pgm.CreateIndex(table="guest", index=expr_idx),
        schema=schema,
        online=False,
    )

    snap = await pgm.introspect_schema(pool, schema)
    by_name = {i.name: i for i in snap.tables["guest"].indexes}
    assert by_name["ix_guest_prefs_gin"].using == "gin"
    assert by_name["ix_guest_prefs_gin"].opclass == "jsonb_path_ops"
    assert by_name["ix_guest_lower_email"].exprs == ("lower(email)",)
