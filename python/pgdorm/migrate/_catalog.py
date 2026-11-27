from pgdorm.schema import Col, Int2, Int4, Table, col, fk, pk


class PgNamespace(Table, schema="pg_catalog", name="pg_namespace", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_namespace`."""

    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgClass(Table, schema="pg_catalog", name="pg_class", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_class`."""

    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = fk(PgNamespace.oid)
    relkind: Col[str] = col()
    relispartition: Col[bool] = col()


class PgAttribute(Table, schema="pg_catalog", name="pg_attribute", read_only=True):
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


class PgConstraint(Table, schema="pg_catalog", name="pg_constraint", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_constraint`."""

    oid: Col[int] = pk()
    conname: Col[str] = col()
    conrelid: Col[int] = fk(PgClass.oid)
    confrelid: Col[int] = col()
    contype: Col[str] = col()
    convalidated: Col[bool] = col()
    conindid: Col[int] = col()


class PgIndex(Table, schema="pg_catalog", name="pg_index", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_index`."""

    indexrelid: Col[int] = pk()
    indrelid: Col[int] = fk(PgClass.oid)
    indnkeyatts: Col[Int2] = col()
    indisunique: Col[bool] = col()
    indisprimary: Col[bool] = col()
    indisvalid: Col[bool] = col()


class PgPartitionedTable(Table, schema="pg_catalog", name="pg_partitioned_table", read_only=True):
    """Read-only ORM model for `pg_catalog.pg_partitioned_table`."""

    partrelid: Col[int] = pk()
    partstrat: Col[str] = col()
