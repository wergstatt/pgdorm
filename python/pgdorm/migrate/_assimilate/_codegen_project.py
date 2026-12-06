from collections.abc import Mapping
from dataclasses import dataclass, replace

from pgdorm.migrate._assimilate._adoption import AdoptionMap, TableMapping
from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan import rewrite_table_column_refs
from pgdorm.migrate.enums import PkStrategy, SurrogatePkType


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldProjection:
    src_by_target: Mapping[str, str]
    mapping_by_target: Mapping[str, TableMapping]
    projected: Mapping[str, TableSnapshot]
    demoted_pks: Mapping[str, tuple[str, ...]]
    ordered_targets: tuple[str, ...]
    cls_by_target: Mapping[str, str]


def snake_to_pascal(name: str) -> str:
    """Convert a `snake_case` table identifier to a PascalCase Python class name."""
    return "".join(part[:1].upper() + part[1:] for part in name.split("_") if part)


def _make_surrogate_column(target_name: str, surrogate_pk: SurrogatePkType) -> ColumnSnapshot:
    surrogate_name = f"{target_name}_id"
    if surrogate_pk is SurrogatePkType.UUIDV7:
        return ColumnSnapshot(
            name=surrogate_name,
            pg_type="uuid",
            nullable=False,
            primary_key=True,
            identity=False,
            default_sql="uuidv7()",
        )
    return ColumnSnapshot(
        name=surrogate_name,
        pg_type="bigint",
        nullable=False,
        primary_key=True,
        identity=True,
    )


def _rewrite_expr(
    expr: str | None,
    tbl_name: str,
    mapping: TableMapping,
) -> str | None:
    if expr is None:
        return None
    t_rename = (tbl_name, mapping.target) if tbl_name != mapping.target else None
    return rewrite_table_column_refs(
        expr,
        mapping.columns,
        table_names=(tbl_name, mapping.target),
        table_rename=t_rename,
    )


def _project_columns(
    tbl: TableSnapshot,
    mapping: TableMapping,
) -> tuple[tuple[ColumnSnapshot, ...], tuple[str, ...], tuple[str, ...]]:
    c_map = mapping.columns
    if mapping.pk_strategy is not PkStrategy.ADD_SURROGATE:
        cols = tuple(
            ColumnSnapshot(
                name=c_map.get(c.name, c.name),
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                identity=c.identity,
                default_sql=c.default_sql,
                generated_expr=_rewrite_expr(c.generated_expr, tbl.name, mapping),
                generated_stored=c.generated_stored,
            )
            for c in tbl.columns
        )
        pk_order = tuple(c_map.get(c, c) for c in tbl.pk_columns())
        return cols, pk_order, ()

    old_pk = tuple(c_map.get(c, c) for c in tbl.pk_columns())
    part_cols = (
        tuple(c_map.get(c, c) for c in tbl.partition_by.columns)
        if tbl.partition_by is not None
        else ()
    )
    part_col_set = set(part_cols)
    demoted = () if part_col_set else old_pk
    surrogate = _make_surrogate_column(mapping.target, mapping.surrogate_pk)
    projected_cols = [surrogate]
    for c in tbl.columns:
        renamed_c = c_map.get(c.name, c.name)
        projected_cols.append(
            ColumnSnapshot(
                name=renamed_c,
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=(renamed_c in part_col_set),
                identity=c.identity,
                default_sql=c.default_sql,
                generated_expr=_rewrite_expr(c.generated_expr, tbl.name, mapping),
                generated_stored=c.generated_stored,
            )
        )
    pk_order = (surrogate.name, *(pc for pc in part_cols if pc != surrogate.name))
    return tuple(projected_cols), pk_order, demoted


def _project_fks(
    tbl: TableSnapshot,
    c_map: Mapping[str, str],
    table_renames: Mapping[str, str],
    col_renames: Mapping[str, Mapping[str, str]],
    schema: str,
) -> tuple[FkSnapshot, ...]:
    fks: list[FkSnapshot] = []
    for fk in tbl.foreign_keys:
        local_cols = tuple(c_map.get(c, c) for c in fk.columns)
        if (fk.ref_schema or schema) == schema and fk.ref_table in table_renames:
            ref_tbl = table_renames[fk.ref_table]
            ref_cmap = col_renames.get(fk.ref_table, {})
            ref_cols = tuple(ref_cmap.get(c, c) for c in fk.ref_columns)
        else:
            ref_tbl = fk.ref_table
            ref_cols = fk.ref_columns
        fks.append(
            FkSnapshot(
                name=fk.name,
                columns=local_cols,
                ref_schema=fk.ref_schema,
                ref_table=ref_tbl,
                ref_columns=ref_cols,
                on_delete=fk.on_delete,
                validated=fk.validated,
                deferrable=fk.deferrable,
                initially_deferred=fk.initially_deferred,
            )
        )
    return tuple(fks)


def project_table(
    tbl: TableSnapshot,
    mapping: TableMapping,
    table_renames: Mapping[str, str],
    col_renames: Mapping[str, Mapping[str, str]],
    schema: str,
) -> tuple[TableSnapshot, tuple[str, ...]]:
    """Project a live `TableSnapshot` into its target assimilated naming & PK layout."""
    c_map = mapping.columns
    cols, proj_pk_order, demoted_pk_cols = _project_columns(tbl, mapping)
    fks = _project_fks(tbl, c_map, table_renames, col_renames, schema)
    uniques = tuple(
        UniqueSnapshot(
            name=u.name,
            columns=tuple(c_map.get(c, c) for c in u.columns),
            nulls_not_distinct=u.nulls_not_distinct,
        )
        for u in tbl.unique_constraints
    )
    indexes = tuple(
        IndexSnapshot(
            name=idx.name,
            columns=tuple(c_map.get(c, c) for c in idx.columns),
            column_orders=idx.column_orders,
            unique=idx.unique,
            nulls_not_distinct=idx.nulls_not_distinct,
            where_sql=_rewrite_expr(idx.where_sql, tbl.name, mapping),
            valid=idx.valid,
            using=idx.using,
            opclass=idx.opclass,
            exprs=idx.exprs,
        )
        for idx in tbl.indexes
    )
    checks = tuple(
        CheckSnapshot(name=ck.name, expr_sql=_rewrite_expr(ck.expr_sql, tbl.name, mapping) or "")
        for ck in tbl.checks
    )
    temporals = tuple(
        TemporalSnapshot(
            name=tc.name,
            columns=tuple(c_map.get(c, c) for c in tc.columns),
            range_column=c_map.get(tc.range_column, tc.range_column),
            is_primary_key=tc.is_primary_key,
        )
        for tc in tbl.temporal_constraints
    )
    part = (
        PartitionSnapshot(
            strategy=tbl.partition_by.strategy,
            columns=tuple(c_map.get(c, c) for c in tbl.partition_by.columns),
        )
        if tbl.partition_by is not None
        else None
    )
    return (
        TableSnapshot(
            name=mapping.target,
            columns=cols,
            primary_key_columns=proj_pk_order,
            primary_key_name=tbl.primary_key_name,
            foreign_keys=fks,
            unique_constraints=uniques,
            indexes=indexes,
            checks=checks,
            temporal_constraints=temporals,
            partition_by=part,
        ),
        demoted_pk_cols,
    )


def _same_schema_deps(
    projected: Mapping[str, TableSnapshot],
    schema: str,
) -> dict[str, set[str]]:
    deps: dict[str, set[str]] = {t: set() for t in projected}
    for tname, tbl in projected.items():
        for fk in tbl.foreign_keys:
            is_local = (fk.ref_schema or schema) == schema
            if is_local and fk.ref_table in projected and fk.ref_table != tname:
                deps[tname].add(fk.ref_table)
    return deps


def topo_order_tables(
    projected: Mapping[str, TableSnapshot],
    type_table_targets: frozenset[str],
    schema: str,
) -> tuple[str, ...]:
    """Order tables so parents precede children; break cycles deterministically."""
    deps = _same_schema_deps(projected, schema)
    ordered: list[str] = []
    remaining = set(projected)
    while remaining:
        ready = [t for t in remaining if not (deps[t] & remaining)]
        pool = ready or list(remaining)
        # Emit TypeTables before regular tables; break ties/cycles deterministically by name.
        pick = min(pool, key=lambda t: (0 if t in type_table_targets else 1, t))
        ordered.append(pick)
        remaining.remove(pick)
    return tuple(ordered)


def build_scaffold_projection(
    snapshot: SchemaSnapshot,
    eff_adoption: AdoptionMap,
) -> ScaffoldProjection:
    table_renames: dict[str, str] = {}
    col_renames: dict[str, Mapping[str, str]] = {}
    src_by_target: dict[str, str] = {}
    mapping_by_target: dict[str, TableMapping] = {}

    for src in sorted(snapshot.tables):
        if src in eff_adoption.ignore_tables:
            continue
        m = eff_adoption.tables.get(src, TableMapping(target=src, pk_strategy=PkStrategy.RENAME))
        table_renames[src] = m.target
        col_renames[src] = m.columns
        src_by_target[m.target] = src
        mapping_by_target[m.target] = m

    projected: dict[str, TableSnapshot] = {}
    demoted_pks: dict[str, tuple[str, ...]] = {}
    for src, target in table_renames.items():
        proj_tbl, demoted = project_table(
            snapshot.tables[src],
            mapping_by_target[target],
            table_renames,
            col_renames,
            snapshot.schema,
        )
        projected[target] = proj_tbl
        if demoted:
            demoted_pks[target] = demoted

    tt_targets = frozenset(t for t, m in mapping_by_target.items() if m.as_type_table)
    ordered_targets = topo_order_tables(projected, tt_targets, snapshot.schema)
    return ScaffoldProjection(
        src_by_target=src_by_target,
        mapping_by_target=mapping_by_target,
        projected=projected,
        demoted_pks=demoted_pks,
        ordered_targets=ordered_targets,
        cls_by_target={t: snake_to_pascal(t) for t in ordered_targets},
    )


def rewrite_table_enum_cols(
    tbl: TableSnapshot, enum_col_renames: Mapping[str, str]
) -> TableSnapshot:
    """Rewrite table constraints and columns to use assimilated enum FK column names."""
    if not enum_col_renames:
        return tbl
    rn = enum_col_renames
    r_tuple = lambda cols: tuple(rn.get(c, c) for c in cols)  # noqa: E731
    rw = lambda s: rewrite_table_column_refs(s, rn, table_names=(tbl.name,))  # noqa: E731
    return replace(
        tbl,
        columns=tuple(replace(c, name=rn.get(c.name, c.name)) for c in tbl.columns),
        primary_key_columns=r_tuple(tbl.pk_columns()),
        unique_constraints=tuple(
            replace(u, columns=r_tuple(u.columns)) for u in tbl.unique_constraints
        ),
        indexes=tuple(
            replace(
                idx,
                columns=r_tuple(idx.columns),
                where_sql=rw(idx.where_sql) if idx.where_sql is not None else None,
            )
            for idx in tbl.indexes
        ),
        checks=tuple(CheckSnapshot(name=ck.name, expr_sql=rw(ck.expr_sql)) for ck in tbl.checks),
        temporal_constraints=tuple(
            TemporalSnapshot(
                name=tc.name,
                columns=r_tuple(tc.columns),
                range_column=rn.get(tc.range_column, tc.range_column),
                is_primary_key=tc.is_primary_key,
            )
            for tc in tbl.temporal_constraints
        ),
        partition_by=(
            PartitionSnapshot(
                strategy=tbl.partition_by.strategy, columns=r_tuple(tbl.partition_by.columns)
            )
            if tbl.partition_by is not None
            else None
        ),
    )
