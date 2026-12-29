"""Table and column DDL compilation helpers backed by `CompiledDdl`."""

from pgdorm.enums import GeneratedMode
from pgdorm.migrate._catalog import ColumnSnapshot, TableSnapshot
from pgdorm.migrate._plan._op_base import format_ident
from pgdorm.model import (
    ColumnIrSpec,
    PartitionBy,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
    format_collation,
)
from pgdorm.query._internal import CompiledDdl, format_column_def


def split_on_delete(on_delete: str | None) -> tuple[str | None, tuple[str, ...]]:
    """Split PG 15+ `'SET NULL (col1, col2)'` into `('SET NULL', ('col1', 'col2'))`."""
    if not on_delete:
        return None, ()
    s = on_delete.strip()
    up = s.upper()
    if up.startswith("SET NULL") and "(" in s and s.endswith(")"):
        inner = s[s.index("(") + 1 : -1]
        cols = tuple(c.strip().strip('"') for c in inner.split(",") if c.strip())
        return "SET NULL", cols
    return s, ()


def format_collation_sql(collation: str | None) -> str | None:
    """Format a PostgreSQL collation name with proper quoting for `COLLATE ...`."""
    if not collation:
        return None
    return format_collation(collation.strip(), quote_fn=lambda p: format_ident(p.strip('"')))


def _col_snapshot_to_ir(col: ColumnSnapshot) -> ColumnIrSpec:
    return ColumnIrSpec(
        name=col.name,
        pg_type=col.pg_type,
        nullable=col.nullable,
        primary_key=col.primary_key,
        identity=col.identity,
        default_sql=col.default_sql,
        generated_expr_sql=col.generated_expr,
        generated_mode=(GeneratedMode.STORED if col.generated_stored else GeneratedMode.VIRTUAL),
        not_null_name=col.not_null_constraint,
        collation=format_collation_sql(col.collation),
    )


def _format_col_sql(col: ColumnSnapshot) -> str:
    return format_column_def(_col_snapshot_to_ir(col))


def build_create_table_sql(
    tbl: TableSnapshot,
    schema: str,
    *,
    defer_fks: frozenset[str] = frozenset(),
) -> str:
    """Compile a `TableSnapshot` into canonical `CREATE [UNLOGGED] TABLE` SQL via `CompiledDdl`."""
    has_temporal_pk = any(tc.is_primary_key for tc in tbl.temporal_constraints)
    col_specs = tuple(_col_snapshot_to_ir(c) for c in tbl.columns)
    active_fks = tuple(
        ResolvedForeignKey(
            name=fk.name,
            columns=fk.columns,
            ref_schema=fk.ref_schema or schema,
            ref_table=fk.ref_table,
            ref_columns=fk.ref_columns,
            on_delete=split_on_delete(fk.on_delete)[0],
            on_delete_columns=split_on_delete(fk.on_delete)[1],
            deferrable=fk.deferrable,
            initially_deferred=fk.initially_deferred,
            enforced=fk.enforced,
            period=fk.period,
        )
        for fk in tbl.foreign_keys
        if fk.name not in defer_fks
    )
    spec = TableIrSpec(
        name=tbl.name,
        schema=schema,
        columns=col_specs,
        pk_order=() if has_temporal_pk else tbl.primary_key_columns,
        pk_name=tbl.primary_key_name,
        foreign_keys=active_fks,
        unique_constraints=tuple(
            ResolvedUnique(name=u.name, columns=u.columns, nulls_not_distinct=u.nulls_not_distinct)
            for u in tbl.unique_constraints
        ),
        checks=tuple(
            ResolvedCheck(name=ck.name, expr_sql=ck.expr_sql, enforced=ck.enforced)
            for ck in tbl.checks
        ),
        temporal_constraints=tuple(
            ResolvedTemporal(
                name=tc.name,
                columns=tc.columns,
                range_column=tc.range_column,
                is_primary_key=tc.is_primary_key,
            )
            for tc in tbl.temporal_constraints
        ),
        excludes=tuple(
            ResolvedExclude(
                name=ex.name, using=ex.using, elements=ex.elements, where_sql=ex.where_sql
            )
            for ex in tbl.excludes
        ),
        partition_by=(
            PartitionBy(strategy=tbl.partition_by.strategy, columns=tbl.partition_by.columns)
            if tbl.partition_by is not None
            else None
        ),
        unlogged=tbl.unlogged,
        storage_params=tbl.storage_params,
    )
    return CompiledDdl.create_table(spec, if_not_exists=True).sql
