"""Typed `pg_catalog` read-only ORM table definitions (`PgNamespace`, `PgClass`, etc.)."""

from datetime import datetime
from typing import Annotated

from pgdorm.model import Col, CustomType, Table, col, logical_fk, pk


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgClass(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = logical_fk(PgNamespace)
    relkind: Col[str] = col()
    relpersistence: Col[str] = col()
    relrowsecurity: Col[bool] = col()
    relforcerowsecurity: Col[bool] = col()
    relispartition: Col[bool] = col()
    reloptions: Col[list[str] | None] = col(default=None)


class PgType(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    typname: Col[str] = col()
    typnamespace: Col[int] = logical_fk(PgNamespace)
    typtype: Col[str] = col()
    typelem: Col[int] = col(default=0)


class PgAttribute(Table, schema="pg_catalog", read_only=True):
    attrelid: Col[int] = logical_fk(PgClass)
    attnum: Col[int] = pk()
    attname: Col[str] = col()
    atttypid: Col[int] = logical_fk(PgType)
    atttypmod: Col[int] = col()
    attnotnull: Col[bool] = col()
    attisdropped: Col[bool] = col()
    attidentity: Col[str] = col()
    attgenerated: Col[str] = col()
    attcollation: Col[int] = col()


class PgAttrdef(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    adrelid: Col[int] = logical_fk(PgClass)
    adnum: Col[int] = col()
    adbin: Col[str] = col()


class PgConstraint(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    conname: Col[str] = col()
    connamespace: Col[int] = logical_fk(PgNamespace)
    contype: Col[str] = col()
    conrelid: Col[int] = logical_fk(PgClass)
    conparentid: Col[int] = col(default=0)
    confrelid: Col[int] = col()
    conkey: Col[list[int] | None] = col(default=None)
    confkey: Col[list[int] | None] = col(default=None)
    convalidated: Col[bool] = col()
    conenforced: Col[bool] = col(default=True)
    condeferrable: Col[bool] = col()
    condeferred: Col[bool] = col()
    conperiod: Col[bool] = col(default=False)
    conislocal: Col[bool] = col(default=True)


class PgIndex(Table, schema="pg_catalog", read_only=True):
    indexrelid: Col[int] = logical_fk(PgClass)
    indrelid: Col[int] = logical_fk(PgClass)
    indisunique: Col[bool] = col()
    indisprimary: Col[bool] = col()
    indisvalid: Col[bool] = col()
    indnullsnotdistinct: Col[bool] = col(default=False)
    indkey: Col[str] = col()
    indnkeyatts: Col[int] = col()


class PgInherits(Table, schema="pg_catalog", read_only=True):
    inhrelid: Col[int] = pk()
    inhparent: Col[int] = pk()
    inhseqno: Col[int] = col()


class PgExtension(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    extname: Col[str] = col()


class PgPolicy(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    polname: Col[str] = col()
    polrelid: Col[int] = logical_fk(PgClass)
    polcmd: Col[str] = col()
    polpermissive: Col[bool] = col()
    polroles: Col[list[int] | None] = col(default=None)
    polqual: Col[str | None] = col(default=None)
    polwithcheck: Col[str | None] = col(default=None)


class PgPolicies(Table, schema="pg_catalog", read_only=True):
    schemaname: Col[str] = col()
    tablename: Col[str] = col()
    policyname: Col[str] = col()
    permissive: Col[str] = col()
    roles: Col[list[str] | None] = col(default=None)
    cmd: Col[str] = col()
    qual: Col[str | None] = col(default=None)
    with_check: Col[str | None] = col(default=None)


class PgDescription(Table, schema="pg_catalog", read_only=True):
    objoid: Col[int] = pk()
    classoid: Col[int] = pk()
    objsubid: Col[int] = pk()
    description: Col[str] = col()


class PgRoles(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    rolname: Col[str] = col()


class PgAuthMembers(Table, schema="pg_catalog", read_only=True):
    roleid: Col[int] = pk()
    member: Col[int] = pk()


class PgDefaultAcl(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    defaclrole: Col[int] = col()
    defaclnamespace: Col[int] = logical_fk(PgNamespace)
    defaclobjtype: Col[str] = col()
    defaclacl: Col[list[str] | None] = col(default=None)


class PgCollation(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    collname: Col[str] = col()
    collnamespace: Col[int] = logical_fk(PgNamespace)


class PgProc(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    proname: Col[str] = col()
    pronamespace: Col[int] = logical_fk(PgNamespace)
    prosrc: Col[str] = col()


class PgTrigger(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    tgrelid: Col[int] = logical_fk(PgClass)
    tgname: Col[str] = col()
    tgfoid: Col[int] = logical_fk(PgProc)
    tgtype: Col[int] = col()
    tgenabled: Col[str] = col()
    tgisinternal: Col[bool] = col(default=False)


class PgPartitionedTable(Table, schema="pg_catalog", read_only=True):
    partrelid: Col[int] = logical_fk(PgClass)
    partstrat: Col[str] = col()
    partattrs: Col[Annotated[str, CustomType("int2vector")]] = col()


class PgStatProgressCreateIndex(Table, schema="pg_catalog", read_only=True):
    pid: Col[int] = pk()
    relid: Col[int] = col()
    index_relid: Col[int] = col()
    phase: Col[str] = col()


class PgStatActivity(Table, schema="pg_catalog", read_only=True):
    pid: Col[int] = pk()
    backend_start: Col[datetime | None] = col(default=None)
    application_name: Col[str | None] = col(default=None)
