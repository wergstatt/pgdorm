import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from tests.test_support import DormSeededEnv
from tests.test_support.dorm import DORM_CORE_TABLES

pytestmark = pytest.mark.integration


async def test_migrate_snapshot_names_every_index_postgres_creates(
    dorm_seeded: DormSeededEnv,
) -> None:
    idx_cls = pgm_catalog.PgClass.alias("i")
    tbl_cls = pgm_catalog.PgClass.alias("t")
    rows = await dorm_seeded.pool.all(
        pgd.select(pgm_catalog.PgIndex)
        .join(idx_cls, on=pgm_catalog.PgIndex.indexrelid == idx_cls.oid)
        .join(tbl_cls, on=pgm_catalog.PgIndex.indrelid == tbl_cls.oid)
        .join(pgm_catalog.PgNamespace, on=tbl_cls.relnamespace == pgm_catalog.PgNamespace.oid)
        .columns(tbl_cls.relname, idx_cls.relname)
        .where(pgm_catalog.PgNamespace.nspname.in_any(["core", "desk", "ops", "security"]))
    )
    live = {(table, index) for table, index in rows}
    snap = pgdm.snapshot_from_tables(*DORM_CORE_TABLES, schema=dorm_seeded.schema)
    indexes = [(t.name, i) for t in snap.tables.values() for i in t.indexes]
    assert {(table, i.name) for table, i in indexes} <= live
    # Nullable single-column FKs get partial `WHERE fk IS NOT NULL` indexes (Rust names them).
    partial = {table for table, i in indexes if i.where_sql is not None}
    assert {"region", "dormitory", "front_desk_note"} <= partial
