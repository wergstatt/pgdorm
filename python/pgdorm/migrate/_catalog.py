from pgdorm.model import Col, Int2, Int4, Table, col, fk, pk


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
    relnamespace: Col[int] = fk(PgNamespace.oid)
    relkind: Col[str] = col()
    relispartition: Col[bool] = col()
    relam: Col[int] = fk(PgAm.oid)
    relrowsecurity: Col[bool] = col()


class PgAttribute(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_attribute`."""

    attrelid: Col[int] = fk(PgClass.oid)
    attname: Col[str] = col()
    atttypid: Col[int] = col()
    atttypmod: Col[Int4] = col()
    attnum: Col[Int2] = col()
    attnotnull: Col[bool] = col()
    attisdropped: Col[bool] = col()
    attidentity: Col[str] = col()
    attgenerated: Col[str] = col()


class PgAttrdef(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_attrdef`."""

    oid: Col[int] = pk()
    adrelid: Col[int] = fk(PgClass.oid)
    adnum: Col[Int2] = col()
    adbin: Col[str] = col()


class PgConstraint(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_constraint`."""

    oid: Col[int] = pk()
    conname: Col[str] = col()
    conrelid: Col[int] = fk(PgClass.oid)
    confrelid: Col[int] = col()
    contype: Col[str] = col()
    convalidated: Col[bool] = col()
    conindid: Col[int] = col()
    conkey: Col[list[Int2] | None] = col(default=None)
    confkey: Col[list[Int2] | None] = col(default=None)
    confdeltype: Col[str] = col()
    confdelsetcols: Col[list[Int2] | None] = col(default=None)


class PgIndex(Table, schema="pg_catalog", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_index`."""

    indexrelid: Col[int] = fk(PgClass.oid)
    indrelid: Col[int] = fk(PgClass.oid)
    indnatts: Col[Int2] = col()
    indnkeyatts: Col[Int2] = col()
    indisunique: Col[bool] = col()
    indisprimary: Col[bool] = col()
    indisvalid: Col[bool] = col()
    indkey: Col[list[Int2]] = col()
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
