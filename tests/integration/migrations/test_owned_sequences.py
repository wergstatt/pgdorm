import uuid

import pytest

from pgdorm.migrate import (
    ColumnSnapshot,
    CreateSchema,
    CreateTable,
    DropSchema,
    TableSnapshot,
    apply_ddl,
    introspect_schema,
    sync_schema,
)
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.ladder import bind_models, residual, schema_pool

pytestmark = pytest.mark.integration


async def test_bigserial_scaffold_and_sync_to_fresh_schema(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    orig_schema = pg_db.schema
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
    _code, app = await bind_models(pg_db, orig_schema)
    assert len(app.tables) == 1
    assert await residual(pg_db, orig_schema, app) == 0

    # 2. sync_schema onto an empty fresh schema succeeds with 0 residual ops on a second plan.
    fresh_schema = f"t_{uuid.uuid4().hex[:12]}_fresh"
    await apply_ddl(pg_db, CreateSchema(schema=fresh_schema), schema=fresh_schema)
    try:
        async with schema_pool(pg_info, fresh_schema) as fresh_pool:
            await sync_schema(fresh_pool, app.tables, title="init_fresh", schema=fresh_schema)
            assert await residual(fresh_pool, fresh_schema, app) == 0
            snap = await introspect_schema(fresh_pool, schema=fresh_schema)
            assert "legacy_item" in snap.tables
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=fresh_schema, if_exists=True, cascade=True),
            schema=fresh_schema,
        )
