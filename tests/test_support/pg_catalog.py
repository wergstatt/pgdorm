"""Read-only PostgreSQL system catalog tables for test assertions."""

import pgdorm as pg


class PgDatabase(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_database`."""

    oid: pg.Col[int] = pg.pk()
    datname: pg.Col[str] = pg.col()
