"""Read-only PostgreSQL system catalog tables for test assertions."""

import pgdorm as pg
import pgdorm.migrate._catalog as pgm_catalog


class PgDatabase(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_database`."""

    oid: pg.Col[int] = pg.pk()
    datname: pg.Col[str] = pg.col()


class PgType(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_type` with I/O function OIDs."""

    oid: pg.Col[int] = pg.pk()
    typname: pg.Col[str] = pg.col()
    typnamespace: pg.Col[int] = pg.fk(
        pgm_catalog.PgNamespace.oid, on_delete=pg.enums.OnDelete.RESTRICT
    )
    typtype: pg.Col[str] = pg.col()
    typbasetype: pg.Col[int] = pg.col()
    typinput: pg.Col[int] = pg.col()
    typoutput: pg.Col[int] = pg.col()
    typreceive: pg.Col[int] = pg.col()
    typsend: pg.Col[int] = pg.col()
    typmodin: pg.Col[int] = pg.col()
    typmodout: pg.Col[int] = pg.col()
    typanalyze: pg.Col[int] = pg.col()
    typsubscript: pg.Col[int] = pg.col()


class PgProc(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_proc`."""

    oid: pg.Col[int] = pg.pk()
    proname: pg.Col[str] = pg.col()
    pronamespace: pg.Col[int] = pg.fk(
        pgm_catalog.PgNamespace.oid, on_delete=pg.enums.OnDelete.RESTRICT
    )
    prokind: pg.Col[str] = pg.col()
    provolatile: pg.Col[str] = pg.col()
    proisstrict: pg.Col[bool] = pg.col()
    proretset: pg.Col[bool] = pg.col()
    pronargs: pg.Col[pg.Int2] = pg.col()
    prorettype: pg.Col[int] = pg.col()
    prosrc: pg.Col[str] = pg.col()


class PgOperator(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_operator`."""

    oid: pg.Col[int] = pg.pk()
    oprcode: pg.Col[int] = pg.col()


class PgCast(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_cast`."""

    oid: pg.Col[int] = pg.pk()
    castfunc: pg.Col[int] = pg.col()


class PgAmproc(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_amproc`."""

    oid: pg.Col[int] = pg.pk()
    amproc: pg.Col[int] = pg.col()


class PgAggregate(pg.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_aggregate`."""

    aggfnoid: pg.Col[int] = pg.pk()
    aggtransfn: pg.Col[int] = pg.col()
    aggfinalfn: pg.Col[int] = pg.col()
    aggcombinefn: pg.Col[int] = pg.col()
    aggserialfn: pg.Col[int] = pg.col()
    aggdeserialfn: pg.Col[int] = pg.col()
    aggmtransfn: pg.Col[int] = pg.col()
    aggminvtransfn: pg.Col[int] = pg.col()
    aggmfinalfn: pg.Col[int] = pg.col()
