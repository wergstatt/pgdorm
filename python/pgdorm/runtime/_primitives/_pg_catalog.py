"""Shared read-only `pg_catalog` projections used by `pgdorm.runtime` internals."""

from pgdorm.model import Col, Table, col, pk


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgClass(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = col()
    relpartbound: Col[str | None] = col()


class PgExtension(Table, schema="pg_catalog", read_only=True):
    extname: Col[str] = pk()
    extversion: Col[str] = col()


class PgInherits(Table, schema="pg_catalog", read_only=True):
    inhrelid: Col[int] = col()
    inhparent: Col[int] = col()
    inhdetachpending: Col[bool] = col()


class PgPolicy(Table, schema="pg_catalog", read_only=True):
    polrelid: Col[int] = col()
    polname: Col[str] = col()


class PgProc(Table, schema="pg_catalog", read_only=True):
    proname: Col[str] = col()
    pronamespace: Col[int] = col()
    provolatile: Col[str] = col()
    proretset: Col[bool] = col()
    prokind: Col[str] = col()


class PgRoles(Table, schema="pg_catalog", read_only=True):
    rolname: Col[str] = pk()
