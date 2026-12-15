import pgdorm as pg
import pgdorm.migrate as pgm
from dorm.db import APP


async def test_migrations_upgrade_from_empty_with_zero_drift(db: pg.Pool) -> None:
    await pgm.upgrade_schema(db, APP.migrations, tables=APP.tables)
    report = await pgm.check_drift(db, tables=APP.tables)
    assert report.in_sync
