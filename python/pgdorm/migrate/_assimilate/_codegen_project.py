from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._assimilate._adoption import AdoptionMap, TableMapping, assimilate_table_name
from pgdorm.migrate._assimilate._codegen_types import render_type_table_block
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
    normalize_pg_type,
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
    target_bare = mapping.target.rsplit(".", 1)[-1]
    t_rename = (tbl_name, target_bare) if tbl_name != target_bare else None
    return rewrite_table_column_refs(
        expr,
        mapping.columns,
        table_names=(tbl_name, target_bare),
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
    demoted = old_pk
    surrogate = _make_surrogate_column(mapping.target.rsplit(".", 1)[-1], mapping.surrogate_pk)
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
    *,
    is_multi: bool = False,
) -> tuple[FkSnapshot, ...]:
    fks: list[FkSnapshot] = []
    tbl_schema = tbl.schema or schema
    for fk in tbl.foreign_keys:
        local_cols = tuple(c_map.get(c, c) for c in fk.columns)
        ref_schema = fk.ref_schema or tbl_schema
        ref_key = f"{ref_schema}.{fk.ref_table}" if is_multi else fk.ref_table
        if (is_multi or ref_schema == tbl_schema) and ref_key in table_renames:
            ref_tbl = table_renames[ref_key].rsplit(".", 1)[-1]
            ref_cmap = col_renames.get(ref_key, {})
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
    *,
    is_multi: bool = False,
) -> tuple[TableSnapshot, tuple[str, ...]]:
    """Project a live `TableSnapshot` into its target assimilated naming & PK layout."""
    c_map = mapping.columns
    cols, proj_pk_order, demoted_pk_cols = _project_columns(tbl, mapping)
    fks = _project_fks(tbl, c_map, table_renames, col_renames, schema, is_multi=is_multi)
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
            exprs=tuple(_rewrite_expr(e, tbl.name, mapping) for e in idx.exprs),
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
            name=mapping.target.rsplit(".", 1)[-1],
            schema=tbl.schema,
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


def _projected_fk_ref(
    fk: FkSnapshot, tbl_schema: str, projected: Mapping[str, TableSnapshot]
) -> str | None:
    ref_schema = fk.ref_schema or tbl_schema
    qual = f"{ref_schema}.{fk.ref_table}"
    if qual in projected:
        return qual
    if ref_schema == tbl_schema and fk.ref_table in projected:
        return fk.ref_table
    return None


def _same_schema_deps(
    projected: Mapping[str, TableSnapshot],
    schema: str,
) -> dict[str, set[str]]:
    deps: dict[str, set[str]] = {t: set() for t in projected}
    for tname, tbl in projected.items():
        tbl_schema = tbl.schema or schema
        for fk in tbl.foreign_keys:
            ref_key = _projected_fk_ref(fk, tbl_schema, projected)
            if ref_key is not None and ref_key != tname:
                deps[tname].add(ref_key)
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

    is_multi = len(snapshot.schemas) > 1 or any("." in k for k in snapshot.tables)
    projected: dict[str, TableSnapshot] = {}
    demoted_pks: dict[str, tuple[str, ...]] = {}
    for src, target in table_renames.items():
        proj_tbl, demoted = project_table(
            snapshot.tables[src],
            mapping_by_target[target],
            table_renames,
            col_renames,
            snapshot.schema,
            is_multi=is_multi,
        )
        projected[target] = proj_tbl
        if demoted:
            demoted_pks[target] = demoted

    tt_targets = frozenset(t for t, m in mapping_by_target.items() if m.as_type_table)
    ordered_targets = topo_order_tables(projected, tt_targets, snapshot.schema)
    bare_counts: dict[str, int] = {}
    for t in ordered_targets:
        bare = t.rsplit(".", 1)[-1]
        bare_counts[bare] = bare_counts.get(bare, 0) + 1
    cls_by_target: dict[str, str] = {}
    for t in ordered_targets:
        bare = t.rsplit(".", 1)[-1]
        if bare_counts[bare] > 1 and "." in t:
            sch = t.split(".", 1)[0]
            cls_by_target[t] = f"{snake_to_pascal(sch)}{snake_to_pascal(bare)}"
        else:
            cls_by_target[t] = snake_to_pascal(bare)
    return ScaffoldProjection(
        src_by_target=src_by_target,
        mapping_by_target=mapping_by_target,
        projected=projected,
        demoted_pks=demoted_pks,
        ordered_targets=ordered_targets,
        cls_by_target=cls_by_target,
    )


def rewrite_table_enum_cols(
    tbl: TableSnapshot, enum_col_renames: Mapping[str, str]
) -> TableSnapshot:
    """Rewrite table constraints and columns to use assimilated enum FK column names."""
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
                exprs=tuple(rw(e) if e is not None else None for e in idx.exprs),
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


@dataclass(frozen=True, kw_only=True, slots=True)
class AssimilatedEnumInfo:
    """Resolved `pg.TypeTable` + `IntEnum` metadata for an assimilated PostgreSQL `ENUM`."""

    enum_name: str
    table_name: str
    cls_name: str
    enum_cls_name: str
    pk_col_name: str


def _matches_used_type(name: str, schema: str, used_types: set[str]) -> bool:
    norm = normalize_pg_type(name)
    if norm in used_types:
        return True
    if "." not in norm and f"{schema}.{norm}" in used_types:
        return True
    return "." in norm and norm.rsplit(".", 1)[-1] in used_types


def collect_referenced_enums(
    snapshot: SchemaSnapshot,
    ignore_tables: frozenset[str],
    enum_types: Mapping[str, Sequence[str]],
) -> frozendict[str, tuple[str, ...]]:
    """Filter `enum_types` to PG enums actually referenced by non-ignored table columns."""
    if not enum_types:
        return frozendict()
    used_types = {
        normalize_pg_type(col.pg_type).removesuffix("[]")
        for tname, tbl in snapshot.tables.items()
        if tname not in ignore_tables
        for col in tbl.columns
    }
    return frozendict(
        {
            name: tuple(labels)
            for name, labels in sorted(enum_types.items())
            if _matches_used_type(name, snapshot.schema, used_types)
        }
    )


def render_assimilated_enums(
    enum_types: Mapping[str, Sequence[str]],
    existing_targets: set[str],
    warnings: list[str],
    blocks: list[str],
) -> tuple[dict[str, AssimilatedEnumInfo], tuple[str, ...]]:
    """Emit `IntEnum` + `pg.TypeTable` blocks for assimilated PG enums."""
    info_by_enum: dict[str, AssimilatedEnumInfo] = {}
    emitted_cls_names: list[str] = []
    used = set(existing_targets) | {normalize_pg_type(n).rsplit(".", 1)[-1] for n in enum_types}
    for enum_name, labels in sorted(enum_types.items()):
        short_name = enum_name.rsplit(".", 1)[-1]
        base_target = assimilate_table_name(short_name, as_type_table=True)
        target = base_target
        suffix = 2
        while target in used:
            target = f"{base_target.removesuffix('_type')}_v{suffix}_type"
            suffix += 1
        used.add(target)
        cls_name = snake_to_pascal(target)
        pk_col = f"{target}_id"
        rows = tuple((str(i), lbl) for i, lbl in enumerate(labels, start=1))
        blocks.append(render_type_table_block(cls_name, rows, warnings, enum_name))
        info = AssimilatedEnumInfo(
            enum_name=enum_name,
            table_name=target,
            cls_name=cls_name,
            enum_cls_name=cls_name,
            pk_col_name=pk_col,
        )
        norm_name = normalize_pg_type(enum_name)
        info_by_enum[norm_name] = info
        if "." in norm_name:
            info_by_enum.setdefault(norm_name.rsplit(".", 1)[-1], info)
        emitted_cls_names.append(cls_name)
    return info_by_enum, tuple(emitted_cls_names)
