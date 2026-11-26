import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB


def test_pyo3_extension_loaded() -> None:
    assert pg.engine_version() == "0.1.0"
    assert pg.min_postgres_version() == 180_000


async def test_postgres_container_ready(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    rows = await pg_db.query_raw("SELECT current_setting('server_version_num')::int")
    assert rows[0][0] >= pg.min_postgres_version()
    assert pg_db.schema.startswith("t_")
    assert pg_info.major_version >= 18
