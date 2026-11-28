from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
    normalize_sql_expr,
    quote_ident,
)
from pgdorm.model import StiVariantInfo, Table, validate_schema_set


def _is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


def _canonical_on_delete(action: str | None, cols: tuple[str, ...]) -> str | None:
    if not action:
        return None
    norm = action.strip().lower().replace(" ", "_")
    if norm == "no_action":
        return None
    if norm == "cascade":
        return "CASCADE"
    if norm == "restrict":
        return "RESTRICT"
    if norm == "set_default":
        return "SET DEFAULT"
    if norm == "set_null":
        if cols:
            cols_sql = ", ".join(quote_ident(c) for c in cols)
            return f"SET NULL ({cols_sql})"
        return "SET NULL"
    return action.upper()  # pragma: no cover - defensive fallback for non-standard action


def snapshot_from_tables(*tables: type[Table], schema: str) -> SchemaSnapshot:
    """Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection."""
    validate_schema_set(tables)
    table_snaps: dict[str, TableSnapshot] = {}
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
            continue
        spec = tbl._to_ir_spec()
        pk_cols = spec.pk_order or tuple(c.name for c in spec.columns if c.primary_key)

        cols: list[ColumnSnapshot] = []
        uniques: list[UniqueSnapshot] = []
        covered_prefixes: list[tuple[str, ...]] = []
        if pk_cols:
            covered_prefixes.append(pk_cols)

        for c in spec.columns:
            cols.append(
                ColumnSnapshot(
                    name=c.name,
                    pg_type=normalize_pg_type(c.pg_type),
                    nullable=c.nullable,
                    not_null_constraint=(
                        None if c.nullable else clamp_pg_ident(f"{spec.name}_{c.name}_not_null")
                    ),
                    not_null_validated=True,
                    primary_key=c.primary_key,
                    identity=c.identity,
                    default_sql=normalize_sql_expr(c.default_sql),
                    generated_expr=(
                        normalize_sql_expr(c.generated.expr_sql) if c.generated else None
                    ),
                    generated_stored=bool(c.generated.stored) if c.generated else False,
                )
            )
            if c.unique and not (len(pk_cols) == 1 and pk_cols[0] == c.name):
                uniques.append(
                    UniqueSnapshot(
                        name=clamp_pg_ident(f"{spec.name}_{c.name}_key"),
                        columns=(c.name,),
                    )
                )
                covered_prefixes.append((c.name,))

        for uq in spec.unique_constraints:
            uq_name = uq.name or clamp_pg_ident(f"{spec.name}_{'_'.join(uq.columns)}_key")
            uniques.append(UniqueSnapshot(name=uq_name, columns=uq.columns))
            covered_prefixes.append(uq.columns)

        temporals: list[TemporalSnapshot] = []
        for tc in spec.temporal_constraints:
            suffix = "pkey" if tc.is_primary_key else "key"
            tc_name = tc.name or clamp_pg_ident(
                f"{spec.name}_{'_'.join((*tc.columns, tc.range_column))}_{suffix}"
            )
            temporals.append(
                TemporalSnapshot(
                    name=tc_name,
                    columns=tc.columns,
                    range_column=tc.range_column,
                    is_primary_key=tc.is_primary_key,
                )
            )

        fks: list[FkSnapshot] = []
        indexes: list[IndexSnapshot] = []
        added_fk_prefixes: list[tuple[str, ...]] = []
        col_by_name = {c.name: c for c in cols}

        for idx_spec in spec.indexes:
            norm_where = normalize_sql_expr(idx_spec.where_sql)
            indexes.append(
                IndexSnapshot(
                    name=clamp_pg_ident(idx_spec.name),
                    columns=idx_spec.columns,
                    unique=idx_spec.unique,
                    where_sql=norm_where,
                    valid=True,
                )
            )
            if norm_where is None and idx_spec.columns:
                covered_prefixes.append(idx_spec.columns)

        for fk_spec in spec.foreign_keys:
            fk_name = fk_spec.name or clamp_pg_ident(
                f"{spec.name}_{'_'.join(fk_spec.columns)}_fkey"
            )
            on_del = _canonical_on_delete(fk_spec.on_delete, fk_spec.on_delete_columns)
            fks.append(
                FkSnapshot(
                    name=fk_name,
                    columns=fk_spec.columns,
                    ref_schema=fk_spec.ref_schema or schema,
                    ref_table=fk_spec.ref_table,
                    ref_columns=fk_spec.ref_columns,
                    on_delete=on_del,
                    validated=True,
                )
            )
            if fk_spec.auto_index and fk_spec.columns:
                already = any(_is_leftmost_prefix(fk_spec.columns, p) for p in covered_prefixes)
                already = already or any(
                    _is_leftmost_prefix(fk_spec.columns, p) for p in added_fk_prefixes
                )
                if not already:
                    where_sql = None
                    if len(fk_spec.columns) == 1 and col_by_name[fk_spec.columns[0]].nullable:
                        where_sql = normalize_sql_expr(
                            f"{quote_ident(fk_spec.columns[0])} IS NOT NULL"
                        )
                    idx_name = clamp_pg_ident(f"idx_{spec.name}_{'_'.join(fk_spec.columns)}")
                    indexes.append(
                        IndexSnapshot(
                            name=idx_name,
                            columns=fk_spec.columns,
                            unique=False,
                            where_sql=where_sql,
                            valid=True,
                        )
                    )
                    added_fk_prefixes.append(fk_spec.columns)

        checks = tuple(
            CheckSnapshot(
                name=chk.name or clamp_pg_ident(f"{spec.name}_check_{i}"),
                expr_sql=normalize_sql_expr(chk.expr_sql) or chk.expr_sql,
                validated=True,
            )
            for i, chk in enumerate(spec.checks, start=1)
        )

        part = (
            PartitionSnapshot(
                strategy=spec.partition_by.strategy.upper(),
                columns=spec.partition_by.columns,
            )
            if spec.partition_by is not None
            else None
        )

        seeds = tuple(
            sorted((str(member.value), code) for member, code in tbl.__pg_type_seeds__)
            if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__
            else ()
        )

        table_snaps[spec.name] = TableSnapshot(
            name=spec.name,
            schema=spec.schema,
            columns=tuple(cols),
            primary_key_columns=pk_cols,
            primary_key_name=clamp_pg_ident(f"{spec.name}_pkey") if pk_cols else None,
            foreign_keys=tuple(sorted(fks, key=lambda f: f.name)),
            unique_constraints=tuple(sorted(uniques, key=lambda u: u.name)),
            checks=tuple(sorted(checks, key=lambda c: c.name)),
            temporal_constraints=tuple(sorted(temporals, key=lambda t: t.name)),
            indexes=tuple(sorted(indexes, key=lambda i: i.name)),
            preserved_constraints=spec.preserved_constraints,
            partition_by=part,
            type_seeds=seeds,
        )
    return SchemaSnapshot(schema=schema, tables=table_snaps)
