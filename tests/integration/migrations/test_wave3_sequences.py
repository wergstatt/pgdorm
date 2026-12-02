import uuid

import pytest

import pgdorm as pg
from pgdorm.migrate import (
    ColumnSnapshot,
    CreateSchema,
    CreateTable,
    DropSchema,
    TableSnapshot,
    apply_ddl,
    introspect_schema,
    plan_migration,
    scaffold_from_db,
    sync_schema,
)
from pgdorm.testing import PgContainerInfo, TestDB

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_bigserial_scaffold_and_sync_to_fresh_schema(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    orig_schema = pg_db.schema
    pg_dsn = pg_info.dsn
    seq_col = ColumnSnapshot(
        name="legacy_item_id",
        pg_type="bigint",
        nullable=False,
        primary_key=True,
        default_sql="nextval('legacy_item_legacy_item_id_seq'::regclass)",
    )
    tbl_snap = TableSnapshot(
        name="legacy_item",
        schema=orig_schema,
        columns=(
            seq_col,
            ColumnSnapshot(name="label", pg_type="text", nullable=False),
        ),
    )
    await apply_ddl(pg_db, CreateTable(table=tbl_snap), schema=orig_schema)

    # 1. scaffold_from_db(mode="bind") plans 0 residual ops on the original schema.
    scaffold = await scaffold_from_db(pg_db, schema=orig_schema, mode="bind")
    ns: dict[str, object] = {}
    exec(compile(scaffold.code, "<scaffold>", "exec"), ns)
    scaffolded_tables = [
        v
        for v in ns.values()
        if isinstance(v, type) and issubclass(v, pg.Table) and v is not pg.Table
    ]
    assert len(scaffolded_tables) == 1

    orig_plan = await plan_migration(pg_db, scaffolded_tables, schema=orig_schema)
    assert orig_plan.ops == ()

    # 2. sync_schema onto an empty fresh schema succeeds with 0 residual ops on a second plan.
    fresh_schema = f"t_{uuid.uuid4().hex[:12]}_fresh"
    await apply_ddl(pg_db, CreateSchema(schema=fresh_schema), schema=fresh_schema)
    try:
        fresh_pool = await pg.Pool.connect(pg_dsn, search_path=fresh_schema)
        try:
            await sync_schema(fresh_pool, scaffolded_tables, schema=fresh_schema)
            second_plan = await plan_migration(fresh_pool, scaffolded_tables, schema=fresh_schema)
            assert second_plan.ops == ()
            snap = await introspect_schema(fresh_pool, schema=fresh_schema)
            assert "legacy_item" in snap.tables
        finally:
            await fresh_pool.close()
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=fresh_schema, if_exists=True, cascade=True),
            schema=fresh_schema,
        )
