import pytest

import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest, Room, RoomAvailability

pytestmark = pytest.mark.integration


async def test_unlogged_table_introspection_live_pg18(dorm_db: TestDB) -> None:
    pool = dorm_db
    schema = RoomAvailability.__pg_schema__
    assert schema is not None
    await pool.create_all(RoomAvailability)

    snap = await pgdm.introspect_schema(pool, schema)
    assert snap.tables["room_availability"].unlogged is True
    assert snap.tables["room"].unlogged is False


async def test_non_btree_and_expression_index_live_pg18(dorm_db: TestDB) -> None:
    pool = dorm_db
    ops_schema = Room.__pg_schema__
    desk_schema = Guest.__pg_schema__
    assert ops_schema is not None
    assert desk_schema is not None

    gin_idx = pgdm.IndexSnapshot(
        name="ix_room_amenities_gin",
        columns=("amenities",),
        using="gin",
    )
    expr_idx = pgdm.IndexSnapshot(
        name="ix_guest_lower_email",
        columns=("expr_lower_email",),
        using="btree",
        exprs=("lower(email)",),
    )
    await pgdm.apply_ddl(
        pool,
        pgdm.CreateIndex(table="room", index=gin_idx),
        schema=ops_schema,
        online=False,
    )
    await pgdm.apply_ddl(
        pool,
        pgdm.CreateIndex(table="guest", index=expr_idx),
        schema=desk_schema,
        online=False,
    )

    ops_snap = await pgdm.introspect_schema(pool, ops_schema)
    desk_snap = await pgdm.introspect_schema(pool, desk_schema)
    assert {i.name: i for i in ops_snap.tables["room"].indexes}[
        "ix_room_amenities_gin"
    ].using == "gin"
    assert {i.name: i for i in desk_snap.tables["guest"].indexes}["ix_guest_lower_email"].exprs == (
        "lower(email)",
    )
