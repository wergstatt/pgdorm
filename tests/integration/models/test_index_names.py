import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from tests.test_support import DormSeededEnv
from tests.test_support.dorm import DORM_CORE_TABLES

pytestmark = pytest.mark.integration


async def test_migrate_snapshot_names_every_index_postgres_creates(
    dorm_seeded: DormSeededEnv,
) -> None:
    rows = await dorm_seeded.pool.all(
        pg.select(pgm_catalog.PgIndexes)
        .columns(pgm_catalog.PgIndexes.tablename, pgm_catalog.PgIndexes.indexname)
        .where(pgm_catalog.PgIndexes.schemaname.in_any(["core", "desk", "ops", "security"]))
    )
    live = {(table, index) for table, index in rows}
    snap = pgm.snapshot_from_tables(*DORM_CORE_TABLES, schema=dorm_seeded.schema)
    indexes = [(t.name, i) for t in snap.tables.values() for i in t.indexes]
    assert {(table, i.name) for table, i in indexes} <= live
    # Nullable single-column FKs get partial `WHERE fk IS NOT NULL` indexes (Rust names them).
    partial = {table for table, i in indexes if i.where_sql is not None}
    assert {"region", "dormitory", "front_desk_note"} <= partial
