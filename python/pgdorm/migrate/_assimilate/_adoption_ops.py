from collections.abc import Mapping
from dataclasses import dataclass, replace

from pgdorm.migrate._assimilate._adoption import (
    AdoptionImpactWarning,
    AdoptionMap,
    TableMapping,
    assimilate_table_name,
)
from pgdorm.migrate._assimilate._audit import CatalogExtras
from pgdorm.migrate._catalog import (
    AdoptionTargetError,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
)
from pgdorm.migrate._plan import (
    AddColumn,
    AddForeignKey,
    AddUnique,
    AlterColumnType,
    BackfillEnumFk,
    DropConstraint,
    MigrationOp,
    RenameColumn,
    RenameTable,
    SetNotNull,
    apply_ops,
    diff_snapshots,
    expr_referenced_columns,
    order_ops_by_dependencies,
)
from pgdorm.migrate.enums import ConstraintKind, PkStrategy


def _detect_trigger_and_view_impacts(
    extras: CatalogExtras,
    affected_tables: set[str],
    warnings: list[AdoptionImpactWarning],
) -> None:
    for trg in extras.triggers:
        if trg.table in affected_tables:
            warnings.append(
                AdoptionImpactWarning(
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    referenced_old=trg.table,
                    detail=(
                        f"Trigger {trg.name!r} on {trg.table!r} calls {trg.function_name}(); "
                        "verify trigger body against renamed table/columns."
                    ),
                    definition=trg.definition,
                )
            )
    for view in extras.views:
        hit_tables = sorted(t for t in view.depends_on_tables if t in affected_tables)
        if hit_tables:
            kind_lbl = "materialized_view" if view.materialized else "view"
            warnings.append(
                AdoptionImpactWarning(
                    object_kind=kind_lbl,
                    object_name=view.name,
                    table=hit_tables[0],
                    referenced_old=", ".join(hit_tables),
                    detail=(
                        f"{kind_lbl.replace('_', ' ').title()} {view.name!r} depends on "
                        f"renamed table(s) {', '.join(hit_tables)}; recreate in external TX if "
                        "column types or definitions change."
                    ),
                    definition=view.definition,
                )
            )


def _detect_routine_and_check_impacts(
    live: SchemaSnapshot,
    extras: CatalogExtras,
    renamed_tables: dict[str, str],
    renamed_cols_by_table: dict[str, dict[str, str]],
    warnings: list[AdoptionImpactWarning],
) -> None:
    watched_idents = set(renamed_tables) | {
        old_c for cmap in renamed_cols_by_table.values() for old_c in cmap
    }
    if watched_idents:
        for rt in extras.routines:
            hits = sorted(expr_referenced_columns(rt.source, watched_idents))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind=rt.kind,
                        object_name=rt.name,
                        table=None,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"{rt.kind.title()} {rt.name!r} body references renamed "
                            f"identifier(s) {', '.join(hits)}; update routine SQL manually."
                        ),
                        definition=rt.definition,
                    )
                )
    for src, cmap in sorted(renamed_cols_by_table.items()):
        tbl = live.tables.get(src)
        if tbl is None:
            continue
        old_set = set(cmap)
        for chk in tbl.checks:
            hits = sorted(expr_referenced_columns(chk.expr_sql, old_set))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind="check",
                        object_name=chk.name,
                        table=src,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"CHECK {chk.name!r} on {src!r} references renamed column(s) "
                            f"{', '.join(hits)}."
                        ),
                    )
                )


def _detect_demoted_pk_fk_impacts(
    live: SchemaSnapshot,
    demoted_pk_tables: set[str],
    warnings: list[AdoptionImpactWarning],
) -> None:
    if not demoted_pk_tables:
        return
    for tname, tbl in sorted(live.tables.items()):
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or live.schema) == live.schema and fk.ref_table in demoted_pk_tables:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind="foreign_key",
                        object_name=fk.name,
                        table=tname,
                        referenced_old=f"{fk.ref_table}({', '.join(fk.ref_columns)})",
                        detail=(
                            f"FK {fk.name!r} on {tname!r} references demoted PK of "
                            f"{fk.ref_table!r}; ensure UNIQUE constraint exists before "
                            "dropping old PK."
                        ),
                    )
                )


def _is_varchar_type(pg_type: str) -> bool:
    norm = normalize_pg_type(pg_type)
    return norm == "character varying" or norm.startswith("character varying(")


def _check_table_view_widenings(
    src: str,
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    views_by_col: dict[tuple[str, str | None], list[str]],
    warnings: list[AdoptionImpactWarning],
) -> None:
    tm = adoption.tables.get(src)
    target_tbl = tm.target if tm is not None else src
    des_tbl = desired.tables.get(target_tbl)
    if des_tbl is None:
        return
    des_cols = des_tbl.column_map()
    for col in live.tables[src].columns:
        target_col = tm.columns.get(col.name, col.name) if tm is not None else col.name
        des_col = des_cols.get(target_col)
        if not _is_varchar_type(col.pg_type) or des_col is None:
            continue
        if normalize_pg_type(des_col.pg_type) != "text":
            continue
        hit_views = sorted(
            set(views_by_col.get((src, col.name), ())) | set(views_by_col.get((src, None), ()))
        )
        if hit_views:
            warnings.append(
                AdoptionImpactWarning(
                    object_kind="view",
                    object_name=", ".join(hit_views),
                    table=src,
                    referenced_old=f"{src}.{col.name}",
                    detail=(
                        f"Skipped cosmetic {col.pg_type} -> text widening on "
                        f"{target_tbl}.{target_col} because dependent view(s) "
                        f"{', '.join(hit_views)} reference it; recreate views to widen."
                    ),
                )
            )


def _detect_view_blocked_type_widenings(
    live: SchemaSnapshot,
    desired: SchemaSnapshot | None,
    adoption: AdoptionMap,
    warnings: list[AdoptionImpactWarning],
) -> None:
    if desired is None or not live.view_dependencies:
        return
    views_by_col: dict[tuple[str, str | None], list[str]] = {}
    for vd in live.view_dependencies:
        views_by_col.setdefault((vd.table_name, vd.column_name), []).append(vd.view_name)
    skip = adoption.ignore_tables | adoption.drop_tables
    for src in sorted(live.tables):
        if src not in skip:
            _check_table_view_widenings(src, live, desired, adoption, views_by_col, warnings)


def detect_rename_impacts(
    adoption: AdoptionMap,
    live: SchemaSnapshot,
    extras: CatalogExtras,
    *,
    desired: SchemaSnapshot | None = None,
) -> tuple[AdoptionImpactWarning, ...]:
    """Identify views, triggers, routines, CHECKs, and FKs affected by planned renames."""
    renamed_tables = {src: tm.target for src, tm in adoption.tables.items() if tm.target != src}
    renamed_cols_by_table = {
        src: {old: new for old, new in tm.columns.items() if old != new}
        for src, tm in adoption.tables.items()
        if any(old != new for old, new in tm.columns.items())
    }
    demoted_pk_tables = {
        src
        for src, tm in adoption.tables.items()
        if tm.pk_strategy is PkStrategy.ADD_SURROGATE
        and src in live.tables
        and any(c.primary_key for c in live.tables[src].columns)
    }
    warnings: list[AdoptionImpactWarning] = []
    _detect_trigger_and_view_impacts(
        extras, set(renamed_tables) | set(renamed_cols_by_table), warnings
    )
    _detect_routine_and_check_impacts(live, extras, renamed_tables, renamed_cols_by_table, warnings)
    _detect_demoted_pk_fk_impacts(live, demoted_pk_tables, warnings)
    _detect_view_blocked_type_widenings(live, desired, adoption, warnings)
    return tuple(warnings)


def _validate_column_mapping(
    src: str, tm: TableMapping, live: SchemaSnapshot, desired: SchemaSnapshot
) -> None:
    live_cols = live.tables[src].column_map()
    des_cols = desired.tables[tm.target].column_map()
    seen_col_targets: dict[str, str] = {}
    for old_c, new_c in sorted(tm.columns.items()):
        if old_c not in live_cols:
            raise AdoptionTargetError(
                f"AdoptionMap source column {src}.{old_c} does not exist in live schema."
            )
        if new_c not in des_cols:
            raise AdoptionTargetError(
                f"AdoptionMap maps {src}.{old_c} -> {tm.target}.{new_c}, "
                "which is not in desired model."
            )
        if new_c in seen_col_targets:
            raise AdoptionTargetError(
                f"AdoptionMap column collision on {src!r}: {seen_col_targets[new_c]!r} "
                f"and {old_c!r} both map to {new_c!r}."
            )
        seen_col_targets[new_c] = old_c


def _validate_unmapped_tables(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    seen_targets: dict[str, str],
    *,
    allow_unmapped_drops: bool,
) -> None:
    classified = set(adoption.tables) | adoption.ignore_tables | adoption.drop_tables
    for live_t in sorted(live.tables):
        if live_t in classified:
            continue
        if live_t in seen_targets:
            raise AdoptionTargetError(
                f"Unmapped live table {live_t!r} collides with mapped target of "
                f"{seen_targets[live_t]!r}."
            )
        if live_t not in desired.tables and not allow_unmapped_drops:
            raise AdoptionTargetError(
                f"Live table {live_t!r} is missing from desired models and not listed in "
                "AdoptionMap.ignore_tables or drop_tables (implicit drops are blocked)."
            )


def validate_adoption_map(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    allow_unmapped_drops: bool = False,
) -> None:
    """Strictly verify bijection, live existence, and zero-implicit-drop invariants."""
    overlap = (
        (set(adoption.tables) & adoption.ignore_tables)
        | (set(adoption.tables) & adoption.drop_tables)
        | (adoption.ignore_tables & adoption.drop_tables)
    )
    if overlap:
        raise AdoptionTargetError(
            f"AdoptionMap classifies table(s) in multiple sets: {sorted(overlap)}"
        )
    for src in sorted(adoption.tables):
        if src not in live.tables:
            raise AdoptionTargetError(
                f"AdoptionMap source table {src!r} does not exist in live schema {live.schema!r}."
            )
    for dt in sorted(adoption.drop_tables):
        if dt not in live.tables:
            raise AdoptionTargetError(
                f"AdoptionMap drop_table {dt!r} does not exist in live schema {live.schema!r}."
            )

    seen_targets: dict[str, str] = {}
    for src, tm in sorted(adoption.tables.items()):
        if tm.target in seen_targets:
            raise AdoptionTargetError(
                f"AdoptionMap target collision: {seen_targets[tm.target]!r} and {src!r} "
                f"both map to {tm.target!r}."
            )
        seen_targets[tm.target] = src
        if tm.target not in desired.tables:
            raise AdoptionTargetError(
                f"AdoptionMap maps {src!r} -> {tm.target!r}, which is not in desired models."
            )
        _validate_column_mapping(src, tm, live, desired)

    _validate_unmapped_tables(
        live, desired, adoption, seen_targets, allow_unmapped_drops=allow_unmapped_drops
    )


def _sequence_renames(pairs: dict[str, str]) -> list[tuple[str, str]]:
    """Order rename pairs `(old -> new)` deterministically, breaking cycles via temp names."""
    pending = {k: v for k, v in pairs.items() if k != v}
    steps: list[tuple[str, str]] = []
    swap_idx = 0
    while pending:
        sources = set(pending)
        free = sorted(old for old, new in pending.items() if new not in sources)
        if free:
            for old in free:
                steps.append((old, pending.pop(old)))
            continue
        old = min(pending)
        new = pending.pop(old)
        tmp = clamp_pg_ident(f"_pgdorm_swap_{swap_idx}_{old}")
        swap_idx += 1
        steps.append((old, tmp))
        pending[tmp] = new
    return steps


def _build_rename_ops(adoption: AdoptionMap, live: SchemaSnapshot) -> list[MigrationOp]:
    rename_ops: list[MigrationOp] = []
    schema_by_name = {t: (tbl.schema or live.schema) for t, tbl in live.tables.items()}
    table_renames = {src: tm.target for src, tm in adoption.tables.items() if tm.target != src}
    for old_t, new_t in _sequence_renames(table_renames):
        t_schema = schema_by_name.get(old_t, live.schema)
        schema_by_name[new_t] = t_schema
        rename_ops.append(
            RenameTable(
                old_name=old_t.rsplit(".", 1)[-1],
                new_name=new_t.rsplit(".", 1)[-1],
                schema=t_schema,
            )
        )
    for src, tm in sorted(adoption.tables.items()):
        t_schema = live.tables[src].schema or live.schema
        target_bare = tm.target.rsplit(".", 1)[-1]
        col_renames = {old: new for old, new in tm.columns.items() if old != new}
        for old_c, new_c in _sequence_renames(col_renames):
            rename_ops.append(
                RenameColumn(table=target_bare, old_name=old_c, new_name=new_c, schema=t_schema)
            )
    return rename_ops


def _collect_demoted_pk_targets(
    adoption: AdoptionMap,
    proj_tables: dict[str, TableSnapshot],
    desired: SchemaSnapshot,
) -> dict[str, tuple[str, ...]]:
    demoted: dict[str, tuple[str, ...]] = {}
    for src, tm in sorted(adoption.tables.items()):
        if tm.pk_strategy is not PkStrategy.ADD_SURROGATE:
            continue
        cur_t = proj_tables[tm.target]
        cur_pk_cols = cur_t.pk_columns()
        if cur_pk_cols and cur_pk_cols != desired.tables[tm.target].pk_columns():
            pk_name = cur_t.primary_key_name or clamp_pg_ident(f"{src}_pkey")
            demoted[tm.target] = cur_pk_cols
            proj_tables[tm.target] = replace(cur_t, primary_key_name=pk_name)
    return demoted


def _rebind_table_fks(
    child_name: str,
    child_tbl: TableSnapshot,
    proj_tables: dict[str, TableSnapshot],
    demoted_pk_targets: dict[str, tuple[str, ...]],
    schema: str,
) -> tuple[list[MigrationOp], list[AddForeignKey], set[tuple[str, frozenset[str]]]]:
    drops: list[MigrationOp] = []
    adds: list[AddForeignKey] = []
    tx_uq: set[tuple[str, frozenset[str]]] = set()
    child_schema = child_tbl.schema or schema
    remaining_fks = []
    for fk in child_tbl.foreign_keys:
        ref_schema = fk.ref_schema or child_schema
        target_tbl = proj_tables.get(fk.ref_table)
        target_schema = (target_tbl.schema or schema) if target_tbl is not None else schema
        demoted_cols = demoted_pk_targets.get(fk.ref_table) if ref_schema == target_schema else None
        if demoted_cols is not None and set(fk.ref_columns) == set(demoted_cols):
            drops.append(
                DropConstraint(
                    table=child_name,
                    name=fk.name,
                    constraint_kind=ConstraintKind.FK,
                    schema=child_schema,
                )
            )
            adds.append(AddForeignKey(table=child_name, fk=fk, schema=child_schema))
            tx_uq.add((fk.ref_table, frozenset(demoted_cols)))
        else:
            remaining_fks.append(fk)
    if len(remaining_fks) != len(child_tbl.foreign_keys):
        proj_tables[child_name] = replace(child_tbl, foreign_keys=tuple(remaining_fks))
    return drops, adds, tx_uq


def _rebind_demoted_pk_fks(
    proj_tables: dict[str, TableSnapshot],
    demoted_pk_targets: dict[str, tuple[str, ...]],
    schema: str,
) -> tuple[list[MigrationOp], list[AddForeignKey], set[tuple[str, frozenset[str]]]]:
    drops: list[MigrationOp] = []
    adds: list[AddForeignKey] = []
    tx_uq_targets: set[tuple[str, frozenset[str]]] = set()
    if not demoted_pk_targets:
        return drops, adds, tx_uq_targets
    for child_name, child_tbl in sorted(proj_tables.items()):
        t_drops, t_adds, t_uq = _rebind_table_fks(
            child_name, child_tbl, proj_tables, demoted_pk_targets, schema
        )
        drops.extend(t_drops)
        adds.extend(t_adds)
        tx_uq_targets.update(t_uq)
    return drops, adds, tx_uq_targets


@dataclass(frozen=True, kw_only=True, slots=True)
class _EnumBackfillPlan:
    table: str
    fk_col: str
    old_col: str
    type_schema: str
    type_table: str
    type_pk: str
    needs_not_null: bool
    not_null_constraint: str | None


def _enum_type_table_map(
    adoption: AdoptionMap, desired: SchemaSnapshot
) -> dict[str, TableSnapshot]:
    mapping: dict[str, TableSnapshot] = {}
    for enum_name in sorted(adoption.enum_types):
        norm = normalize_pg_type(enum_name)
        short = norm.rsplit(".", 1)[-1]
        base_target = assimilate_table_name(short, as_type_table=True)
        tt = desired.tables.get(base_target)
        if tt is None:
            stem = f"{base_target.removesuffix('_type')}_v"
            tt = next(
                (
                    t
                    for tname, t in sorted(desired.tables.items())
                    if tname.startswith(stem) and tname.endswith("_type") and t.type_seeds
                ),
                None,
            )
        if tt is not None:
            mapping[norm] = tt
            mapping.setdefault(short, tt)
    return mapping


def _plan_table_enum_backfills(
    tname: str,
    cur_tbl: TableSnapshot,
    des_tbl: TableSnapshot,
    enum_tt_map: Mapping[str, TableSnapshot],
    default_schema: str,
) -> list[_EnumBackfillPlan]:
    cur_cols, des_cols = cur_tbl.column_map(), des_tbl.column_map()
    used_fk_cols: set[str] = set()
    plans: list[_EnumBackfillPlan] = []
    for col in cur_tbl.columns:
        if col.name in des_cols:
            continue
        norm_ty = normalize_pg_type(col.pg_type)
        tt = enum_tt_map.get(norm_ty) or enum_tt_map.get(norm_ty.rsplit(".", 1)[-1])
        if tt is None:
            continue
        fk = next(
            (
                f
                for f in des_tbl.foreign_keys
                if len(f.columns) == 1
                and len(f.ref_columns) == 1
                and f.ref_table == tt.name
                and f.columns[0] not in cur_cols
                and f.columns[0] not in used_fk_cols
            ),
            None,
        )
        if fk is None:
            continue
        fk_col_name = fk.columns[0]
        des_col = des_cols.get(fk_col_name)
        if des_col is None:  # pragma: no cover - FK column always exists in desired table
            continue
        used_fk_cols.add(fk_col_name)
        plans.append(
            _EnumBackfillPlan(
                table=tname,
                fk_col=fk_col_name,
                old_col=col.name,
                type_schema=fk.ref_schema or tt.schema or default_schema,
                type_table=tt.name,
                type_pk=fk.ref_columns[0],
                needs_not_null=not des_col.nullable,
                not_null_constraint=des_col.not_null_constraint,
            )
        )
    return plans


def _collect_enum_backfills(
    projected: SchemaSnapshot, desired: SchemaSnapshot, adoption: AdoptionMap
) -> dict[tuple[str, str], _EnumBackfillPlan]:
    if not adoption.enum_types:
        return {}
    enum_tt_map = _enum_type_table_map(adoption, desired)
    if not enum_tt_map:
        return {}
    plans: dict[tuple[str, str], _EnumBackfillPlan] = {}
    for tname in sorted(set(projected.tables) & set(desired.tables)):
        for plan in _plan_table_enum_backfills(
            tname, projected.tables[tname], desired.tables[tname], enum_tt_map, desired.schema
        ):
            plans[(plan.table, plan.fk_col)] = plan
    return plans


def _is_cosmetic_varchar_to_text(old_type: str, new_type: str) -> bool:
    old_norm = normalize_pg_type(old_type)
    new_norm = normalize_pg_type(new_type)
    return new_norm == "text" and (
        old_norm == "character varying" or old_norm.startswith("character varying(")
    )


def _view_dependent_target_cols(
    live: SchemaSnapshot, adoption: AdoptionMap
) -> frozenset[tuple[str, str]]:
    deps: set[tuple[str, str]] = set()
    for vd in live.view_dependencies:
        tm = adoption.tables.get(vd.table_name)
        target_tbl = tm.target if tm is not None else vd.table_name
        if vd.column_name is None:
            deps.add((target_tbl, ""))
        else:
            target_col = (
                tm.columns.get(vd.column_name, vd.column_name) if tm is not None else vd.column_name
            )
            deps.add((target_tbl, target_col))
    return frozenset(deps)


def _stamp_op_schema(
    op: MigrationOp, table_schemas: Mapping[str, str], default_schema: str
) -> MigrationOp:
    if (
        isinstance(op, (DropConstraint, AddForeignKey, RenameColumn, BackfillEnumFk))
        and op.schema is None
    ):
        return replace(op, schema=table_schemas.get(op.table, default_schema))
    if (
        isinstance(op, RenameTable) and op.schema is None
    ):  # pragma: no cover - schema stamped on build
        return replace(op, schema=table_schemas.get(op.old_name, default_schema))
    return op


def _expand_enum_backfill(op: AddColumn, bf: _EnumBackfillPlan) -> list[MigrationOp]:
    expanded: list[MigrationOp] = [
        replace(op, column=replace(op.column, nullable=True, not_null_constraint=None)),
        BackfillEnumFk(
            table=bf.table,
            fk_col=bf.fk_col,
            old_col=bf.old_col,
            type_table=bf.type_table,
            type_pk=bf.type_pk,
            type_schema=bf.type_schema,
        ),
    ]
    if bf.needs_not_null:
        expanded.append(
            SetNotNull(table=bf.table, column=bf.fk_col, constraint_name=bf.not_null_constraint)
        )
    return expanded


def build_adoption_ops(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    allow_unmapped_drops: bool = False,
) -> tuple[MigrationOp, ...]:
    """Validate `adoption`, emit cycle-safe renames + PK assimilation, and diff remaining gaps."""
    validate_adoption_map(live, desired, adoption, allow_unmapped_drops=allow_unmapped_drops)
    live_managed = SchemaSnapshot(
        schema=live.schema,
        tables={k: v for k, v in live.tables.items() if k not in adoption.ignore_tables},
    )
    rename_ops = _build_rename_ops(adoption, live_managed)
    projected = apply_ops(live_managed, rename_ops)

    proj_tables = dict(projected.tables)
    demoted = _collect_demoted_pk_targets(adoption, proj_tables, desired)
    fk_drops, fk_adds, tx_uq_targets = _rebind_demoted_pk_fks(proj_tables, demoted, desired.schema)

    raw_diff = diff_snapshots(
        SchemaSnapshot(schema=projected.schema, tables=proj_tables),
        desired,
        canonical_desired=canonical_desired,
    )
    view_dep_cols = _view_dependent_target_cols(live, adoption)
    enum_backfills = _collect_enum_backfills(projected, desired, adoption)
    diff_ops: list[MigrationOp] = []
    for op in raw_diff:
        if (
            isinstance(op, AlterColumnType)
            and op.old_type is not None
            and _is_cosmetic_varchar_to_text(op.old_type, op.new_type)
            and ((op.table, op.column) in view_dep_cols or (op.table, "") in view_dep_cols)
        ):
            continue
        if (
            isinstance(op, AddColumn)
            and (bf := enum_backfills.get((op.table, op.column.name))) is not None
        ):
            diff_ops.extend(_expand_enum_backfill(op, bf))
        elif (
            isinstance(op, AddUnique) and (op.table, frozenset(op.unique.columns)) in tx_uq_targets
        ):
            diff_ops.append(replace(op, transactional_only=True))
        else:
            diff_ops.append(op)
    diff_add_fk_keys = {
        (op.table, op.fk.columns, op.fk.ref_table, op.fk.ref_columns)
        for op in diff_ops
        if isinstance(op, AddForeignKey)
    }
    extra_adds: list[MigrationOp] = [
        op
        for op in fk_adds
        if (op.table, op.fk.columns, op.fk.ref_table, op.fk.ref_columns) not in diff_add_fk_keys
    ]
    table_schemas: dict[str, str] = {}
    for t, tbl in (*projected.tables.items(), *desired.tables.items()):
        eff_sch = tbl.schema or desired.schema
        table_schemas[t] = eff_sch
        table_schemas[tbl.name] = eff_sch
    post_rename = order_ops_by_dependencies(
        [
            _stamp_op_schema(op, table_schemas, desired.schema)
            for op in (*fk_drops, *diff_ops, *extra_adds)
        ],
        schema=desired.schema,
        current=projected,
    )
    return (*rename_ops, *post_rename)
