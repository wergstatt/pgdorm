from pgdorm.enums import OnDelete
from pgdorm.model import Col, Float4, Int2, Int4, Table, col, fk, pk


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_namespace`."""

    oid: Col[int] = pk()
    nspname: Col[str] = col()


class _NamespaceAclScope:
    class PgNamespace(Table, schema="pg_catalog", read_only=True):
        """Internal `pg_namespace` projection exposing `nspacl` without changing `PgNamespace`."""

        oid: Col[int] = pk()
        nspname: Col[str] = col()
        nspacl: Col[list[str] | None] = col(default=None)


PgNamespaceAcl = _NamespaceAclScope.PgNamespace


class PgAm(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_am`."""

    oid: Col[int] = pk()
    amname: Col[str] = col()


class PgClass(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_class`."""

    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    relkind: Col[str] = col()
    relpersistence: Col[str] = col()
    relispartition: Col[bool] = col()
    relam: Col[int] = fk(PgAm.oid, on_delete=OnDelete.RESTRICT)
    relrowsecurity: Col[bool] = col()
    relforcerowsecurity: Col[bool] = col()
    reltuples: Col[Float4] = col()
    reloptions: Col[list[str] | None] = col(default=None)


class PgAttribute(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_attribute`."""

    attrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    attname: Col[str] = col()
    atttypid: Col[int] = col()
    atttypmod: Col[Int4] = col()
    attnum: Col[Int2] = col()
    attndims: Col[Int2] = col()
    attnotnull: Col[bool] = col()
    attisdropped: Col[bool] = col()
    attidentity: Col[str] = col()
    attgenerated: Col[str] = col()
    attcollation: Col[int] = col()


class PgCollation(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_collation`."""

    oid: Col[int] = pk()
    collname: Col[str] = col()
    collnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)


class PgAttrdef(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_attrdef`."""

    oid: Col[int] = pk()
    adrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    adnum: Col[Int2] = col()
    adbin: Col[str] = col()


class PgConstraint(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_constraint`."""

    oid: Col[int] = pk()
    conname: Col[str] = col()
    conrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    confrelid: Col[int] = col()
    conparentid: Col[int] = col()
    contype: Col[str] = col()
    convalidated: Col[bool] = col()
    conindid: Col[int] = col()
    conkey: Col[list[Int2] | None] = col(default=None)
    confkey: Col[list[Int2] | None] = col(default=None)
    confdeltype: Col[str] = col()
    confupdtype: Col[str] = col()
    condeferrable: Col[bool] = col()
    condeferred: Col[bool] = col()
    conenforced: Col[bool] = col()
    conperiod: Col[bool] = col()
    confdelsetcols: Col[list[Int2] | None] = col(default=None)


class PgIndex(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_index`."""

    indexrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    indrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    indnatts: Col[Int2] = col()
    indnkeyatts: Col[Int2] = col()
    indisunique: Col[bool] = col()
    indnullsnotdistinct: Col[bool] = col()
    indisprimary: Col[bool] = col()
    indisvalid: Col[bool] = col()
    indkey: Col[list[Int2]] = col()
    indoption: Col[list[Int2]] = col()
    indpred: Col[str | None] = col(default=None)


class PgPartitionedTable(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_partitioned_table`."""

    partrelid: Col[int] = pk()
    partstrat: Col[str] = col()
    partattrs: Col[list[Int2]] = col()


class PgType(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_type`."""

    oid: Col[int] = pk()
    typname: Col[str] = col()
    typnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    typtype: Col[str] = col()


class PgExtension(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_extension`."""

    oid: Col[int] = pk()
    extname: Col[str] = col()
    extnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)


class PgPolicy(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_policy`."""

    oid: Col[int] = pk()
    polname: Col[str] = col()
    polrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    polcmd: Col[str] = col()
    polpermissive: Col[bool] = col()
    polroles: Col[list[int]] = col()
    polqual: Col[str | None] = col(default=None)
    polwithcheck: Col[str | None] = col(default=None)


class PgRoles(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_roles`."""

    oid: Col[int] = pk()
    rolname: Col[str] = col()


class PgDepend(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_depend`."""

    classid: Col[int] = col()
    objid: Col[int] = col()
    refclassid: Col[int] = col()
    refobjid: Col[int] = col()
    refobjsubid: Col[Int4] = col()
    deptype: Col[str] = col()


class PgDefaultAcl(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_default_acl`."""

    oid: Col[int] = pk()
    defaclrole: Col[int] = col()
    defaclnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    defaclobjtype: Col[str] = col()
    defaclacl: Col[list[str] | None] = col(default=None)


class PgDescription(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_description`."""

    objoid: Col[int] = col()
    classoid: Col[int] = col()
    objsubid: Col[Int4] = col()
    description: Col[str] = col()


class PgInherits(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_inherits`."""

    inhrelid: Col[int] = col()
    inhparent: Col[int] = col()


class PgStatProgressCreateIndex(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_stat_progress_create_index`."""

    pid: Col[int] = col()
    index_relid: Col[int] = col()
