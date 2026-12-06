from collections.abc import Mapping

from pgdorm._pgdorm import auto_fk_indexes, clamp_pg_ident, quote_ident
from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
)
from pgdorm.migrate._catalog._snapshot import SchemaSnapshot
from pgdorm.model import (
    AnyTable,
    StiVariantInfo,
    TableIrSpec,
    auto_ck_ident,
    auto_fk_ident,
    auto_nn_ident,
    auto_pk_ident,
    auto_temporal_ident,
    auto_uq_ident,
    required_extensions,
    validate_schema_set,
)

_SIMPLE_ON_DELETE: frozendict[str, str] = frozendict(
    {"cascade": "CASCADE", "restrict": "RESTRICT", "set_default": "SET DEFAULT"}
)


def _canonical_on_delete(action: str | None, cols: tuple[str, ...]) -> str | None:
    norm = (action or "").strip().lower().replace(" ", "_")
    if norm in ("", "no_action"):
        return None
    if simple := _SIMPLE_ON_DELETE.get(norm):
        return simple
    if norm == "set_null":
        if cols:
            cols_sql = ", ".join(quote_ident(c) for c in cols)
            return f"SET NULL ({cols_sql})"
        return "SET NULL"
    return norm.upper()  # pragma: no cover - defensive fallback for non-standard action


def _build_columns_and_uniques(
    tbl: TableIrSpec,
    pk_cols: tuple[str, ...],
    server_managed_cols: frozenset[str],
    col_comments: Mapping[str, str | None] = frozendict(),
) -> tuple[tuple[ColumnSnapshot, ...], tuple[UniqueSnapshot, ...]]:
    cols: list[ColumnSnapshot] = []
    uniques: list[UniqueSnapshot] = []

    for c in tbl.columns:
        cols.append(
            ColumnSnapshot(
                name=c.name,
                pg_type=normalize_pg_type(c.pg_type),
                nullable=c.nullable,
                not_null_constraint=None if c.nullable else auto_nn_ident(tbl.name, c.name),
                not_null_validated=True,
                primary_key=c.primary_key,
                identity=c.identity,
                default_sql=normalize_sql_expr(c.default_sql),
                generated_expr=normalize_sql_expr(c.generated.expr_sql) if c.generated else None,
                generated_stored=bool(c.generated.stored) if c.generated else False,
                server_managed=c.name in server_managed_cols,
                comment=col_comments.get(c.name),
            )
        )
        if c.unique and not (len(pk_cols) == 1 and pk_cols[0] == c.name):
            uniques.append(
                UniqueSnapshot(
                    name=auto_uq_ident(tbl.name, (c.name,)),
                    columns=(c.name,),
                    nulls_not_distinct=c.nulls_not_distinct,
                )
            )

    for uq in tbl.unique_constraints:
        uq_name = uq.name or auto_uq_ident(tbl.name, uq.columns)
        uniques.append(
            UniqueSnapshot(
                name=uq_name, columns=uq.columns, nulls_not_distinct=uq.nulls_not_distinct
            )
        )
    return tuple(cols), tuple(sorted(uniques, key=lambda u: u.name))


def _build_fks_and_indexes(
    tbl: TableIrSpec, schema: str
) -> tuple[tuple[FkSnapshot, ...], tuple[IndexSnapshot, ...]]:
    indexes: list[IndexSnapshot] = []
    for idx_spec in tbl.indexes:
        norm_where = normalize_sql_expr(idx_spec.where_sql)
        indexes.append(
            IndexSnapshot(
                name=clamp_pg_ident(idx_spec.name),
                columns=idx_spec.columns,
                column_orders=idx_spec.column_orders,
                unique=idx_spec.unique,
                nulls_not_distinct=idx_spec.nulls_not_distinct,
                where_sql=norm_where,
                valid=True,
                using=idx_spec.using,
                opclass=idx_spec.opclass,
                exprs=tuple(
                    normalize_sql_expr(e) if e is not None else None for e in idx_spec.exprs
                ),
            )
        )
    indexes.extend(
        IndexSnapshot(
            name=name,
            columns=tuple(cols),
            unique=False,
            where_sql=normalize_sql_expr(where_sql),
            valid=True,
        )
        for name, cols, where_sql in auto_fk_indexes(tbl)
    )

    fks: list[FkSnapshot] = []
    for fk_spec in tbl.foreign_keys:
        fk_name = fk_spec.name or auto_fk_ident(
            tbl.name, fk_spec.columns, fk_spec.ref_table, fk_spec.ref_columns
        )
        fks.append(
            FkSnapshot(
                name=fk_name,
                columns=fk_spec.columns,
                ref_schema=fk_spec.ref_schema or schema,
                ref_table=fk_spec.ref_table,
                ref_columns=fk_spec.ref_columns,
                on_delete=_canonical_on_delete(fk_spec.on_delete, fk_spec.on_delete_columns),
                validated=fk_spec.enforced,
                deferrable=fk_spec.deferrable,
                initially_deferred=fk_spec.initially_deferred,
                enforced=fk_spec.enforced,
            )
        )
    return tuple(sorted(fks, key=lambda f: f.name)), tuple(sorted(indexes, key=lambda i: i.name))


def _snapshot_one_table(tbl: AnyTable, schema: str) -> TableSnapshot:
    spec = tbl._to_ir_spec()
    pk_cols = spec.pk_order or tuple(c.name for c in spec.columns if c.primary_key)
    server_managed_cols = frozenset(
        name for name, col_desc in tbl.__pg_columns__.items() if col_desc.server_managed
    )
    col_comments = {name: c.comment for name, c in tbl.__pg_columns__.items() if c.comment}
    cols, uniques = _build_columns_and_uniques(spec, pk_cols, server_managed_cols, col_comments)
    fks, indexes = _build_fks_and_indexes(spec, schema)
    temporals = tuple(
        sorted(
            (
                TemporalSnapshot(
                    name=tc.name
                    or auto_temporal_ident(
                        spec.name, tc.columns, tc.range_column, is_pk=tc.is_primary_key
                    ),
                    columns=tc.columns,
                    range_column=tc.range_column,
                    is_primary_key=tc.is_primary_key,
                )
                for tc in spec.temporal_constraints
            ),
            key=lambda t: t.name,
        )
    )
    checks = tuple(
        sorted(
            (
                CheckSnapshot(
                    name=chk.name or auto_ck_ident(spec.name, chk.expr_sql),
                    expr_sql=normalize_sql_expr(chk.expr_sql) or chk.expr_sql,
                    validated=chk.enforced,
                    enforced=chk.enforced,
                )
                for chk in spec.checks
            ),
            key=lambda c: c.name,
        )
    )
    part = (
        PartitionSnapshot(
            strategy=spec.partition_by.strategy.upper(), columns=spec.partition_by.columns
        )
        if spec.partition_by is not None
        else None
    )
    seeds = tuple(
        sorted((str(member.value), code) for member, code in tbl.__pg_type_seeds__)
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__
        else ()
    )
    return TableSnapshot(
        name=spec.name,
        schema=spec.schema,
        columns=cols,
        primary_key_columns=pk_cols,
        primary_key_name=auto_pk_ident(spec.name, pk_cols) if pk_cols else None,
        foreign_keys=fks,
        unique_constraints=uniques,
        checks=checks,
        temporal_constraints=temporals,
        indexes=indexes,
        preserved_constraints=spec.preserved_constraints,
        partition_by=part,
        type_seeds=seeds,
        unlogged=spec.unlogged,
        comment=getattr(tbl, "__pg_comment__", None),
    )


def snapshot_from_tables(
    *tables: AnyTable, schema: str, schema_comment: str | None = None
) -> SchemaSnapshot:
    """Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection."""
    validate_schema_set(tables)
    active = [
        tbl
        for tbl in tables
        if not tbl.__pg_abstract__
        and not tbl.__pg_read_only__
        and tbl.__pg_temp_mode__ is None
        and not isinstance(tbl.__pg_inheritance__, StiVariantInfo)
    ]
    app_schemas = tuple(sorted({tbl.__pg_schema__ or schema for tbl in active}))
    multi = len(app_schemas) > 1
    emit_schemas = (
        app_schemas
        if multi or (bool(app_schemas) and app_schemas[0] not in ("public", schema))
        else ()
    )
    table_snaps: dict[str, TableSnapshot] = {}
    for tbl in active:
        eff_schema = tbl.__pg_schema__ or schema
        snap = _snapshot_one_table(tbl, eff_schema)
        key = f"{eff_schema}.{snap.name}" if multi else snap.name
        table_snaps[key] = snap
    exts = required_extensions(tables)
    return SchemaSnapshot(
        schema=schema,
        schemas=emit_schemas,
        tables=table_snaps,
        extensions=exts,
        schema_comment=schema_comment,
    )
