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
    FrozenRegistry,
    Registry,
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
        return f"SET NULL ({', '.join(quote_ident(c) for c in cols)})" if cols else "SET NULL"
    return norm.upper()  # pragma: no cover - defensive fallback for non-standard action


def _build_columns_and_uniques(
    tbl: TableIrSpec, pk_cols: tuple[str, ...], raw_tbl: AnyTable
) -> tuple[tuple[ColumnSnapshot, ...], tuple[UniqueSnapshot, ...]]:
    col_descs = raw_tbl.__pg_columns__
    cols = tuple(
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
            server_managed=bool(col_descs[c.name].server_managed) if c.name in col_descs else False,
            comment=col_descs[c.name].comment if c.name in col_descs else None,
        )
        for c in tbl.columns
    )
    uniques = [
        UniqueSnapshot(
            name=auto_uq_ident(tbl.name, (c.name,)),
            columns=(c.name,),
            nulls_not_distinct=c.nulls_not_distinct,
        )
        for c in tbl.columns
        if c.unique and pk_cols != (c.name,)
    ]
    uniques.extend(
        UniqueSnapshot(
            name=uq.name or auto_uq_ident(tbl.name, uq.columns),
            columns=uq.columns,
            nulls_not_distinct=uq.nulls_not_distinct,
        )
        for uq in tbl.unique_constraints
    )
    return cols, tuple(sorted(uniques, key=lambda u: u.name))


def _build_fks_and_indexes(
    tbl: TableIrSpec, schema: str
) -> tuple[tuple[FkSnapshot, ...], tuple[IndexSnapshot, ...]]:
    indexes = [
        IndexSnapshot(
            name=clamp_pg_ident(s.name),
            columns=s.columns,
            column_orders=s.column_orders,
            unique=s.unique,
            nulls_not_distinct=s.nulls_not_distinct,
            where_sql=normalize_sql_expr(s.where_sql),
            valid=True,
            using=s.using,
            opclass=s.opclass,
            exprs=tuple(normalize_sql_expr(e) if e is not None else None for e in s.exprs),
        )
        for s in tbl.indexes
    ]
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
    fks = [
        FkSnapshot(
            name=s.name or auto_fk_ident(tbl.name, s.columns, s.ref_table, s.ref_columns),
            columns=s.columns,
            ref_schema=s.ref_schema or schema,
            ref_table=s.ref_table,
            ref_columns=s.ref_columns,
            on_delete=_canonical_on_delete(s.on_delete, s.on_delete_columns),
            validated=s.enforced,
            deferrable=s.deferrable,
            initially_deferred=s.initially_deferred,
            enforced=s.enforced,
        )
        for s in tbl.foreign_keys
    ]
    return tuple(sorted(fks, key=lambda f: f.name)), tuple(sorted(indexes, key=lambda i: i.name))


def _snapshot_one_table(tbl: AnyTable, schema: str) -> TableSnapshot:
    spec = tbl._to_ir_spec()
    pk_cols = spec.pk_order or tuple(c.name for c in spec.columns if c.primary_key)
    cols, uniques = _build_columns_and_uniques(spec, pk_cols, tbl)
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


def _unpack_snapshot_inputs(
    tables: tuple[AnyTable | Registry | FrozenRegistry, ...],
) -> tuple[AnyTable, ...]:
    for item in tables:
        if isinstance(item, (tuple, list, set, frozenset)):
            raise TypeError(
                f"snapshot_from_tables() does not accept a bare {type(item).__name__}; "
                "pass `snapshot_from_tables(*TABLES, schema=...)` or a `pg.Registry`."
            )
    if len(tables) == 1 and isinstance(tables[0], (Registry, FrozenRegistry)):
        return tables[0].tables
    if any(isinstance(item, (Registry, FrozenRegistry)) for item in tables):
        raise TypeError(
            "snapshot_from_tables() accepts either a single pg.Registry/FrozenRegistry "
            "or individual tables, not both."
        )
    return tuple(t for t in tables if not isinstance(t, (Registry, FrozenRegistry)))


def snapshot_from_tables(
    *tables: AnyTable | Registry | FrozenRegistry,
    schema: str,
) -> SchemaSnapshot:
    """Convert `pg.Table` classes or a `pg.Registry` into a canonical `SchemaSnapshot`."""
    phys_tables = _unpack_snapshot_inputs(tables)
    validate_schema_set(phys_tables)
    active = [
        tbl
        for tbl in phys_tables
        if not tbl.__pg_abstract__
        and not tbl.__pg_read_only__
        and tbl.__pg_temp_mode__ is None
        and not isinstance(tbl.__pg_inheritance__, StiVariantInfo)
    ]
    app_schemas = tuple(sorted({tbl.__pg_schema__ or schema for tbl in active}))
    multi = len(app_schemas) > 1
    emit_schemas = (
        app_schemas if multi or (bool(app_schemas) and app_schemas[0] != "public") else ()
    )
    table_snaps = {
        (f"{eff_schema}.{snap.name}" if multi else snap.name): snap
        for tbl in active
        for eff_schema in (tbl.__pg_schema__ or schema,)
        for snap in (_snapshot_one_table(tbl, eff_schema),)
    }
    return SchemaSnapshot(
        schema=schema,
        schemas=emit_schemas,
        tables=table_snaps,
        extensions=tuple(sorted(required_extensions(phys_tables))),
    )
