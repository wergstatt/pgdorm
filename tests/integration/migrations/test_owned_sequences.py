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

    # 1. scaffold_from_db() assimilates SERIAL PK to identity and syncs cleanly to a fresh schema.
    code, app = await bind_models(pg_db, orig_schema)
    assert len(app.tables) == 1

    # 2. sync_schema onto an empty fresh schema succeeds with 0 residual ops on a second plan.
    fresh_schema = f"t_{uuid.uuid4().hex[:12]}_fresh"
    fresh_ns: dict[str, object] = {}
    exec(
        compile(
            code.replace(f"schema={orig_schema!r}", f"schema={fresh_schema!r}")
            .replace(f"schemas=({orig_schema!r},)", f"schemas=({fresh_schema!r},)")
            .replace("schema='public'", f"schema={fresh_schema!r}")
            .replace("schemas=('public',)", f"schemas=({fresh_schema!r},)"),
            "<fresh_owned_seq>",
            "exec",
        ),
        fresh_ns,
    )
    fresh_app = fresh_ns["APP"]
    from pgdorm.migrate import MigrationApp

    assert isinstance(fresh_app, MigrationApp)
    async with schema_pool(pg_info, fresh_schema) as fresh_pool:
        await apply_ddl(fresh_pool, CreateSchema(schema=fresh_schema), schema=fresh_schema)
        try:
            await sync_schema(fresh_pool, fresh_app.tables, title="init_fresh", schema=fresh_schema)
            assert await residual(fresh_pool, fresh_schema, fresh_app) == 0
            snap = await introspect_schema(fresh_pool, schema=fresh_schema)
            assert "legacy_item" in snap.tables
        finally:
            await apply_ddl(
                fresh_pool,
                DropSchema(schema=fresh_schema, if_exists=True, cascade=True),
                schema=fresh_schema,
            )
