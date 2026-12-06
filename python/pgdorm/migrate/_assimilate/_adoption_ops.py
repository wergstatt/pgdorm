from collections.abc import Mapping
from dataclasses import replace

from pgdorm.migrate._assimilate._adoption_models import AdoptionMap, TableMapping
from pgdorm.migrate._catalog import (
    AdoptionTargetError,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
)
from pgdorm.migrate._plan import (
    AddForeignKey,
    AddUnique,
    AlterColumnType,
    DropConstraint,
    MigrationOp,
    RenameColumn,
    RenameTable,
    apply_ops,
    diff_snapshots,
    order_ops_by_dependencies,
)
from pgdorm.migrate.enums import ConstraintKind, PkStrategy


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
        rename_ops.append(RenameTable(old_name=old_t, new_name=new_t, schema=t_schema))
    for src, tm in sorted(adoption.tables.items()):
        t_schema = live.tables[src].schema or live.schema
        col_renames = {old: new for old, new in tm.columns.items() if old != new}
        for old_c, new_c in _sequence_renames(col_renames):
            rename_ops.append(
                RenameColumn(table=tm.target, old_name=old_c, new_name=new_c, schema=t_schema)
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
) -> tuple[list[MigrationOp], list[AddForeignKey], set[tuple[str, tuple[str, ...]]]]:
    drops: list[MigrationOp] = []
    adds: list[AddForeignKey] = []
    tx_uq: set[tuple[str, tuple[str, ...]]] = set()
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
            tx_uq.add((fk.ref_table, demoted_cols))
        else:
            remaining_fks.append(fk)
    if len(remaining_fks) != len(child_tbl.foreign_keys):
        proj_tables[child_name] = replace(child_tbl, foreign_keys=tuple(remaining_fks))
    return drops, adds, tx_uq


def _rebind_demoted_pk_fks(
    proj_tables: dict[str, TableSnapshot],
    demoted_pk_targets: dict[str, tuple[str, ...]],
    schema: str,
) -> tuple[list[MigrationOp], list[AddForeignKey], set[tuple[str, tuple[str, ...]]]]:
    drops: list[MigrationOp] = []
    adds: list[AddForeignKey] = []
    tx_uq_targets: set[tuple[str, tuple[str, ...]]] = set()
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
    if isinstance(op, (DropConstraint, AddForeignKey, RenameColumn)) and op.schema is None:
        return replace(op, schema=table_schemas.get(op.table, default_schema))
    if (
        isinstance(op, RenameTable) and op.schema is None
    ):  # pragma: no cover - schema stamped on build
        return replace(op, schema=table_schemas.get(op.old_name, default_schema))
    return op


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
    diff_ops: list[MigrationOp] = []
    for op in raw_diff:
        if (
            isinstance(op, AlterColumnType)
            and op.old_type is not None
            and _is_cosmetic_varchar_to_text(op.old_type, op.new_type)
            and ((op.table, op.column) in view_dep_cols or (op.table, "") in view_dep_cols)
        ):
            continue
        if isinstance(op, AddUnique) and (op.table, op.unique.columns) in tx_uq_targets:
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
    table_schemas = {
        **{t: (tbl.schema or live.schema) for t, tbl in projected.tables.items()},
        **{t: (tbl.schema or desired.schema) for t, tbl in desired.tables.items()},
    }
    post_rename = order_ops_by_dependencies(
        [
            _stamp_op_schema(op, table_schemas, desired.schema)
            for op in (*fk_drops, *diff_ops, *extra_adds)
        ],
        schema=desired.schema,
        current=projected,
    )
    return (*rename_ops, *post_rename)
