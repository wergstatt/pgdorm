from pgdorm.enums import OnDelete
from pgdorm.model import Col, Float4, Int2, Int4, Table, col, fk, pk


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_namespace`."""

    oid: Col[int] = pk()
    nspname: Col[str] = col()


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


class PgIndexes(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_indexes`."""

    schemaname: Col[str] = col()
    tablename: Col[str] = col()
    indexname: Col[str] = col()
    indexdef: Col[str] = col()


class PgTables(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_tables`."""

    schemaname: Col[str] = col()
    tablename: Col[str] = col()
    tableowner: Col[str] = col()


class PgType(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_type`."""

    oid: Col[int] = pk()
    typname: Col[str] = col()
    typnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    typtype: Col[str] = col()
    typbasetype: Col[int] = col()
    typinput: Col[int] = col()
    typoutput: Col[int] = col()
    typreceive: Col[int] = col()
    typsend: Col[int] = col()
    typmodin: Col[int] = col()
    typmodout: Col[int] = col()
    typanalyze: Col[int] = col()
    typsubscript: Col[int] = col()


class PgEnum(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_enum`."""

    oid: Col[int] = pk()
    enumtypid: Col[int] = fk(PgType.oid, on_delete=OnDelete.RESTRICT)
    enumsortorder: Col[float] = col()
    enumlabel: Col[str] = col()


class PgProc(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_proc`."""

    oid: Col[int] = pk()
    proname: Col[str] = col()
    pronamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    prokind: Col[str] = col()
    provolatile: Col[str] = col()
    proisstrict: Col[bool] = col()
    proretset: Col[bool] = col()
    pronargs: Col[Int2] = col()
    prorettype: Col[int] = col()
    prosrc: Col[str] = col()


class PgTrigger(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_trigger`."""

    oid: Col[int] = pk()
    tgrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    tgname: Col[str] = col()
    tgisinternal: Col[bool] = col()
    tgfoid: Col[int] = fk(PgProc.oid, on_delete=OnDelete.RESTRICT)


class PgInherits(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_inherits`."""

    inhrelid: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    inhparent: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)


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


class PgRewrite(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_rewrite`."""

    oid: Col[int] = pk()
    ev_class: Col[int] = fk(PgClass.oid, on_delete=OnDelete.RESTRICT)
    rulename: Col[str] = col()


class PgDepend(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_depend`."""

    classid: Col[int] = col()
    objid: Col[int] = fk(PgRewrite.oid, on_delete=OnDelete.RESTRICT)
    refclassid: Col[int] = col()
    refobjid: Col[int] = col()
    refobjsubid: Col[Int4] = col()
    deptype: Col[str] = col()


class PgSequences(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_sequences`."""

    schemaname: Col[str] = col()
    sequencename: Col[str] = col()
    data_type: Col[str] = col()
    start_value: Col[int] = col()
    min_value: Col[int] = col()
    max_value: Col[int] = col()
    increment_by: Col[int] = col()
    cycle: Col[bool] = col()
    cache_size: Col[int] = col()
    last_value: Col[int | None] = col()


class PgOperator(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_operator`."""

    oid: Col[int] = pk()
    oprcode: Col[int] = col()


class PgCast(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_cast`."""

    oid: Col[int] = pk()
    castfunc: Col[int] = col()


class PgAmproc(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_amproc`."""

    oid: Col[int] = pk()
    amproc: Col[int] = col()


class PgAggregate(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_aggregate`."""

    aggfnoid: Col[int] = pk()
    aggtransfn: Col[int] = col()
    aggfinalfn: Col[int] = col()
    aggcombinefn: Col[int] = col()
    aggserialfn: Col[int] = col()
    aggdeserialfn: Col[int] = col()
    aggmtransfn: Col[int] = col()
    aggminvtransfn: Col[int] = col()
    aggmfinalfn: Col[int] = col()
