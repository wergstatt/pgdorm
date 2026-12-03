import pgdorm as pg
import pgdorm.migrate as pgm
from dorm.db import APP


async def test_migrations_upgrade_from_empty_with_zero_drift(pg_db: pg.Pool) -> None:
    await pgm.upgrade_schema(pg_db, APP.migrations, tables=APP.tables)
    report = await pgm.check_drift(pg_db, tables=APP.tables)
    assert report.in_sync
