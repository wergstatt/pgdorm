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
from pgdorm.model import (
    AnyTable,
    StiVariantInfo,
    TableIrSpec,
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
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


def is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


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
) -> tuple[tuple[ColumnSnapshot, ...], tuple[UniqueSnapshot, ...], list[tuple[str, ...]]]:
    cols: list[ColumnSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    covered: list[tuple[str, ...]] = [pk_cols] if pk_cols else []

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
            covered.append((c.name,))

    for uq in tbl.unique_constraints:
        uq_name = uq.name or auto_uq_ident(tbl.name, uq.columns)
        uniques.append(
            UniqueSnapshot(
                name=uq_name, columns=uq.columns, nulls_not_distinct=uq.nulls_not_distinct
            )
        )
        covered.append(uq.columns)
    return tuple(cols), tuple(sorted(uniques, key=lambda u: u.name)), covered


def _build_fks_and_indexes(
    tbl: TableIrSpec,
    schema: str,
    col_by_name: dict[str, ColumnSnapshot],
    covered: list[tuple[str, ...]],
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
            )
        )
        if norm_where is None and idx_spec.columns:
            covered.append(idx_spec.columns)

    fks: list[FkSnapshot] = []
    added_fk_prefixes: list[tuple[str, ...]] = []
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
                validated=True,
                deferrable=fk_spec.deferrable,
                initially_deferred=fk_spec.initially_deferred,
            )
        )
        if fk_spec.auto_index and fk_spec.columns:
            _maybe_add_fk_index(
                tbl.name, fk_spec.columns, col_by_name, covered, added_fk_prefixes, indexes
            )
    return tuple(sorted(fks, key=lambda f: f.name)), tuple(sorted(indexes, key=lambda i: i.name))


def _maybe_add_fk_index(
    table_name: str,
    fk_cols: tuple[str, ...],
    col_by_name: dict[str, ColumnSnapshot],
    covered: list[tuple[str, ...]],
    added_fk_prefixes: list[tuple[str, ...]],
    indexes: list[IndexSnapshot],
) -> None:
    if any(is_leftmost_prefix(fk_cols, p) for p in (*covered, *added_fk_prefixes)):
        return
    raw_where = (
        f"{quote_ident(fk_cols[0])} IS NOT NULL"
        if len(fk_cols) == 1 and col_by_name[fk_cols[0]].nullable
        else None
    )
    where_sql = normalize_sql_expr(raw_where) if raw_where is not None else None
    indexes.append(
        IndexSnapshot(
            name=auto_ix_ident(table_name, fk_cols, where_sql=raw_where),
            columns=fk_cols,
            unique=False,
            where_sql=where_sql,
            valid=True,
        )
    )
    added_fk_prefixes.append(fk_cols)


def _snapshot_one_table(tbl: AnyTable, schema: str) -> TableSnapshot:
    spec = tbl._to_ir_spec()
    pk_cols = spec.pk_order or tuple(c.name for c in spec.columns if c.primary_key)
    server_managed_cols = frozenset(
        name for name, col_desc in tbl.__pg_columns__.items() if col_desc.server_managed
    )
    cols, uniques, covered = _build_columns_and_uniques(spec, pk_cols, server_managed_cols)
    fks, indexes = _build_fks_and_indexes(spec, schema, {c.name: c for c in cols}, covered)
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
                    validated=True,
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
    )


def snapshot_from_tables(*tables: AnyTable, schema: str) -> SchemaSnapshot:
    """Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection."""
    validate_schema_set(tables)
    table_snaps: dict[str, TableSnapshot] = {}
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
            continue
        snap = _snapshot_one_table(tbl, schema)
        table_snaps[snap.name] = snap
    exts = required_extensions(tables)
    return SchemaSnapshot(schema=schema, tables=table_snaps, extensions=exts)
