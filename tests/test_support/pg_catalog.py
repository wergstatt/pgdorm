"""Read-only PostgreSQL system catalog tables for test assertions."""

import pgdorm as pgd
import pgdorm.migrate._catalog as pgm_catalog


class PgDatabase(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_database`."""

    oid: pgd.Col[int] = pgd.pk()
    datname: pgd.Col[str] = pgd.col()


class PgType(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_type` with I/O function OIDs."""

    oid: pgd.Col[int] = pgd.pk()
    typname: pgd.Col[str] = pgd.col()
    typnamespace: pgd.Col[int] = pgd.fk(
        pgm_catalog.PgNamespace.oid, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    typtype: pgd.Col[str] = pgd.col()
    typbasetype: pgd.Col[int] = pgd.col()
    typinput: pgd.Col[int] = pgd.col()
    typoutput: pgd.Col[int] = pgd.col()
    typreceive: pgd.Col[int] = pgd.col()
    typsend: pgd.Col[int] = pgd.col()
    typmodin: pgd.Col[int] = pgd.col()
    typmodout: pgd.Col[int] = pgd.col()
    typanalyze: pgd.Col[int] = pgd.col()
    typsubscript: pgd.Col[int] = pgd.col()


class PgProc(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_proc`."""

    oid: pgd.Col[int] = pgd.pk()
    proname: pgd.Col[str] = pgd.col()
    pronamespace: pgd.Col[int] = pgd.fk(
        pgm_catalog.PgNamespace.oid, on_delete=pgd.enums.OnDelete.RESTRICT
    )
    prokind: pgd.Col[str] = pgd.col()
    provolatile: pgd.Col[str] = pgd.col()
    proisstrict: pgd.Col[bool] = pgd.col()
    proretset: pgd.Col[bool] = pgd.col()
    pronargs: pgd.Col[pgd.types.Int2] = pgd.col()
    prorettype: pgd.Col[int] = pgd.col()
    prosrc: pgd.Col[str] = pgd.col()


class PgOperator(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_operator`."""

    oid: pgd.Col[int] = pgd.pk()
    oprcode: pgd.Col[int] = pgd.col()


class PgCast(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_cast`."""

    oid: pgd.Col[int] = pgd.pk()
    castfunc: pgd.Col[int] = pgd.col()


class PgAmproc(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_amproc`."""

    oid: pgd.Col[int] = pgd.pk()
    amproc: pgd.Col[int] = pgd.col()


class PgAggregate(pgd.Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_aggregate`."""

    aggfnoid: pgd.Col[int] = pgd.pk()
    aggtransfn: pgd.Col[int] = pgd.col()
    aggfinalfn: pgd.Col[int] = pgd.col()
    aggcombinefn: pgd.Col[int] = pgd.col()
    aggserialfn: pgd.Col[int] = pgd.col()
    aggdeserialfn: pgd.Col[int] = pgd.col()
    aggmtransfn: pgd.Col[int] = pgd.col()
    aggminvtransfn: pgd.Col[int] = pgd.col()
    aggmfinalfn: pgd.Col[int] = pgd.col()
