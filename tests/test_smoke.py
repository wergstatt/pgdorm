from datetime import datetime

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import PgContainerInfo, TestDB


def test_pyo3_extension_loaded() -> None:
    assert pg.engine_version() == "0.1.0"
    assert pg.min_postgres_version() == 180_000


def test_schema_hygiene_singular_names_and_own_pk_lint() -> None:
    class WorkOrder(pg.Table):
        work_order_id: Col[int] = pg.pk(default=pg.identity())
        code: Col[str] = pg.col()

    assert WorkOrder.__pg_table__ == "work_order"

    class CustomNamed(pg.Table, name="billing_item"):
        billing_item_id: Col[int] = pg.pk(default=pg.identity())

    assert CustomNamed.__pg_table__ == "billing_item"

    # Missing PK rejected
    with pytest.raises(pg.SchemaLintError, match="no_pk_id"):

        class NoPk(pg.Table):
            title: Col[str] = pg.col()

    # Bare `id` instead of `<table_name>_id` rejected
    with pytest.raises(pg.SchemaLintError, match="widget_id"):

        class Widget(pg.Table):
            id: Col[int] = pg.pk(default=pg.identity())

    # Composite PK on regular table rejected (guides user toward own PK + pg.Unique)
    with pytest.raises(pg.SchemaLintError, match=r"pg\.Unique"):

        class LineItem(pg.Table):
            order_id: Col[int] = pg.pk()
            line_no: Col[int] = pg.pk()

    # Partitioned table must include both `<table_name>_id` and partition key in PK
    with pytest.raises(pg.SchemaLintError, match="sensor_log_id"):

        class SensorLog(pg.Table, partition_by=pg.PartitionBy.range("logged_at")):
            event_id: Col[int] = pg.pk(default=pg.identity())
            logged_at: Col[datetime] = pg.pk()

    # Explicit opt-out for brownfield/legacy schemas works cleanly
    class LegacyJoin(pg.Table, name="legacy_joins", strict_pk=False):
        left_id: Col[int] = pg.pk()
        right_id: Col[int] = pg.pk()

    assert LegacyJoin.__pg_table__ == "legacy_joins"


async def test_postgres_container_ready(pg_db: TestDB, pg_info: PgContainerInfo) -> None:
    rows = await pg_db.query_raw("SELECT current_setting('server_version_num')::int")
    assert rows[0][0] >= pg.min_postgres_version()
    assert pg_db.schema.startswith("t_")
    assert pg_info.major_version >= 18
