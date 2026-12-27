"""Schema-level diffing, drift detection, and column rename hint helpers."""

from collections.abc import Mapping

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    DriftItem,
    DriftReport,
    HasSchemaAttr,
    HasTableAttr,
    HasTargetTableAttr,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._diff_rbac import _diff_roles_and_grants
from pgdorm.migrate._plan._diff_table import _tbl_ref, diff_existing_table
from pgdorm.migrate._plan._op_base import PlanOp
from pgdorm.migrate._plan._ops_constraints import AddForeignKey
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_ext_coll import CreateExtension
from pgdorm.migrate._plan._ops_index import DropIndex
from pgdorm.migrate._plan._ops_maint import SetComment
from pgdorm.migrate._plan._ops_policy import CreatePolicy
from pgdorm.migrate._plan._ops_rls import EnableRls
from pgdorm.migrate._plan._ops_table import CreateSchema, CreateTable, DropTable
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate._plan._renames import apply_rename_overrides, format_rename_hints
from pgdorm.migrate.enums import ConstraintKind


def _table_key_map(snap: SchemaSnapshot) -> dict[tuple[str, str], TableSnapshot]:
    out: dict[tuple[str, str], TableSnapshot] = {}
    for key, tbl in snap.tables.items():
        sch = tbl.schema or (key.split(".", 1)[0] if "." in key else snap.schema)
        out[(sch, tbl.name)] = tbl
    return out


def _ops_for_new_table(
    tbl: TableSnapshot,
    default_schema: str,
    *,
    multi_schema: bool,
    comment_table: str | None = None,
) -> list[PlanOp]:
    tref = _tbl_ref(tbl, default_schema, multi_schema=multi_schema)
    ops: list[PlanOp] = [CreateTable(table=tbl)]
    ctbl = (
        comment_table
        if comment_table is not None
        else (f"{tbl.schema}.{tbl.name}" if tbl.schema else tref)
    )
    if tbl.comment is not None:
        ops.append(SetComment(table=ctbl, comment=tbl.comment))
    ops.extend(
        SetComment(table=ctbl, column=col.name, comment=col.comment)
        for col in tbl.columns
        if col.comment is not None
    )
    if tbl.rls_enabled:
        ops.append(EnableRls(table=tref, force=tbl.rls_forced))
    ops.extend(CreatePolicy.from_snapshot(tref, pol) for pol in tbl.policies)
    if tbl.type_seeds:
        pk_col = next(
            (c for c in tbl.columns if c.primary_key), tbl.columns[0] if tbl.columns else None
        )
        if pk_col is not None:
            ops.append(
                SyncTypeTable(
                    table=tref,
                    pk_column=pk_col.name,
                    pk_pg_type=pk_col.pg_type,
                    seeds=tbl.type_seeds,
                )
            )
    return ops


def _diff_schemas_and_extensions(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    cur_map: dict[tuple[str, str], TableSnapshot],
    des_map: dict[tuple[str, str], TableSnapshot],
    extension_schemas: Mapping[str, str] | None,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    cur_schemas = set(current.schemas) | {s for s, _ in cur_map}
    if current.tables and not current.schemas:
        cur_schemas.add(current.schema)
    all_schemas = set(desired.schemas) | {s for s, _ in des_map}
    created_schemas: set[str] = set()
    for sch in sorted(all_schemas):
        if sch not in cur_schemas and sch != "public":
            ops.append(CreateSchema(schema=sch, if_not_exists=True))
            created_schemas.add(sch)

    cur_exts = set(current.extensions)
    ext_sch_map = dict(extension_schemas or {})
    for ext in sorted(set(desired.extensions) - cur_exts):
        if ext == "plpgsql":
            continue
        ext_sch = ext_sch_map.get(ext, "public")
        if ext_sch != "public" and ext_sch not in cur_schemas and ext_sch not in created_schemas:
            ops.append(CreateSchema(schema=ext_sch, if_not_exists=True))
            created_schemas.add(ext_sch)
        ops.append(CreateExtension(name=ext, schema=ext_sch))
    return ops


def _rebind_table_fks(
    ops: list[PlanOp],
    cur_tbl: TableSnapshot,
    des_tbl: TableSnapshot,
    rebuilt_keys: set[tuple[str, str]],
    existing_drops: set[tuple[str, str]],
    existing_adds: set[tuple[str, str]],
    *,
    default_schema: str,
    multi_schema: bool,
) -> None:
    tref = _tbl_ref(des_tbl, default_schema, multi_schema=multi_schema)
    des_fks = {fk.name: fk for fk in des_tbl.foreign_keys}
    for fk in cur_tbl.foreign_keys:
        if (fk.ref_schema or default_schema, fk.ref_table) not in rebuilt_keys:
            continue
        if (tref, fk.name) not in existing_drops:
            ops.append(DropConstraint(table=tref, name=fk.name, constraint_kind=ConstraintKind.FK))
        if fk.name in des_fks and (tref, fk.name) not in existing_adds:
            ops.append(AddForeignKey(table=tref, fk=des_fks[fk.name]))


def _rebind_fks_for_rebuilt_tables(
    ops: list[PlanOp],
    cur_map: dict[tuple[str, str], TableSnapshot],
    des_map: dict[tuple[str, str], TableSnapshot],
    rebuilt_keys: set[tuple[str, str]],
    *,
    default_schema: str,
    multi_schema: bool,
) -> None:
    if not rebuilt_keys:
        return
    existing_drops = {(o.table, o.name) for o in ops if isinstance(o, DropConstraint)}
    existing_adds = {(o.table, o.fk.name) for o in ops if isinstance(o, AddForeignKey)}
    for key, cur_tbl in sorted(cur_map.items()):
        if key in rebuilt_keys or key not in des_map:
            continue
        _rebind_table_fks(
            ops,
            cur_tbl,
            des_map[key],
            rebuilt_keys,
            existing_drops,
            existing_adds,
            default_schema=default_schema,
            multi_schema=multi_schema,
        )


def _diff_tables(
    cur_map: dict[tuple[str, str], TableSnapshot],
    des_map: dict[tuple[str, str], TableSnapshot],
    can_map: dict[tuple[str, str], TableSnapshot],
    *,
    default_schema: str,
    multi_schema: bool,
    all_exts: tuple[str, ...],
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    rebuilt_keys: set[tuple[str, str]] = set()
    for key, des_tbl in sorted(des_map.items()):
        cur_tbl = cur_map.get(key)
        if cur_tbl is None:
            ops.extend(_ops_for_new_table(des_tbl, default_schema, multi_schema=multi_schema))
        elif cur_tbl.partition_by != des_tbl.partition_by:
            rebuilt_keys.add(key)
            tref = (
                f"{des_tbl.schema}.{des_tbl.name}"
                if multi_schema and des_tbl.schema
                else des_tbl.name
            )
            ops.append(DropTable(table=tref))
            ops.extend(
                _ops_for_new_table(
                    des_tbl, default_schema, multi_schema=multi_schema, comment_table=tref
                )
            )
        else:
            ops.extend(
                diff_existing_table(
                    cur_tbl,
                    des_tbl,
                    canon_des=can_map.get(key),
                    default_schema=default_schema,
                    multi_schema=multi_schema,
                    extensions=all_exts,
                )
            )
    _rebind_fks_for_rebuilt_tables(
        ops,
        cur_map,
        des_map,
        rebuilt_keys,
        default_schema=default_schema,
        multi_schema=multi_schema,
    )
    for key, cur_tbl in sorted(cur_map.items()):
        if key not in des_map:
            ops.append(
                DropTable(table=_tbl_ref(cur_tbl, default_schema, multi_schema=multi_schema))
            )
    return ops


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    extension_schemas: Mapping[str, str] | None = None,
) -> tuple[PlanOp, ...]:
    """Diff `current` and `desired` snapshots into topologically ordered `MigrationOp`s."""
    default_schema = desired.schema or current.schema
    cur_map = _table_key_map(current)
    des_map = _table_key_map(desired)
    can_map = _table_key_map(canonical_desired) if canonical_desired is not None else {}
    multi_schema = (
        len(set(desired.schemas) | set(current.schemas)) > 1
        or any("." in k for k in current.tables)
        or any("." in k for k in desired.tables)
    )
    all_exts = tuple(sorted(set(current.extensions) | set(desired.extensions)))
    ops = _diff_schemas_and_extensions(current, desired, cur_map, des_map, extension_schemas)
    ops.extend(
        _diff_tables(
            cur_map,
            des_map,
            can_map,
            default_schema=default_schema,
            multi_schema=multi_schema,
            all_exts=all_exts,
        )
    )
    dropped_tables = frozenset(k for k in cur_map if k not in des_map)
    ops.extend(
        _diff_roles_and_grants(
            current,
            desired,
            default_schema=default_schema,
            multi_schema=multi_schema,
            dropped_tables=dropped_tables,
        )
    )
    return tuple(order_ops_by_dependencies(ops, schema=default_schema, current=current))


def _ambiguous_table_names(recorded: SchemaSnapshot, live: SchemaSnapshot) -> set[str]:
    bare_schemas: dict[str, set[str]] = {}
    for snap in (recorded, live):
        for k, t in snap.tables.items():
            sch = t.schema or (k.split(".", 1)[0] if "." in k else snap.schema)
            bare_schemas.setdefault(t.name, set()).add(sch)
    return {name for name, schs in bare_schemas.items() if len(schs) > 1}


def _missing_baseline_drift_items(
    recorded: SchemaSnapshot,
    live: SchemaSnapshot,
    ambiguous_names: set[str],
) -> list[DriftItem]:
    items: list[DriftItem] = [
        DriftItem(
            kind="create_extension",
            table="",
            detail=f"Missing extension '{ext}'",
            schema=recorded.schema,
        )
        for ext in sorted(set(recorded.extensions) - set(live.extensions))
        if ext != "plpgsql"
    ]
    live_roles = {r.name for r in live.roles}
    items.extend(
        DriftItem(
            kind="create_role",
            table="",
            detail=f"Missing role '{r.name}'",
            schema=recorded.schema,
        )
        for r in sorted(recorded.roles, key=lambda x: x.name)
        if r.name not in live_roles
    )
    # Wiped TypeTable seeds in live DB are drift (even though diff skips empty desired seeds)
    rec_map = _table_key_map(recorded)
    live_map = _table_key_map(live)
    for (sch, tname), rec_tbl in sorted(rec_map.items()):
        live_tbl = live_map.get((sch, tname))
        if live_tbl is not None and rec_tbl.type_seeds and not live_tbl.type_seeds:
            lbl = f"{sch}.{tname}" if tname in ambiguous_names else tname
            items.append(
                DriftItem(
                    kind="sync_type_table",
                    table=lbl,
                    detail=f"TypeTable '{lbl}' has all rows missing",
                    schema=sch,
                )
            )
    return items


def _drift_table_label(op: PlanOp, ambiguous_names: set[str]) -> str:
    raw_tbl: object = None
    if isinstance(op, HasTargetTableAttr) and op.target_table:
        raw_tbl = op.target_table
    elif isinstance(op, HasTableAttr):
        raw_tbl = op.table
    if not isinstance(raw_tbl, str) or not raw_tbl:
        return ""
    bare = raw_tbl.split(".", 1)[-1]
    return raw_tbl if bare in ambiguous_names else bare


def _op_to_drift_item(
    op: PlanOp,
    invalid_set: set[tuple[str, str]],
    ambiguous_names: set[str],
) -> DriftItem | None:
    if isinstance(op, CreateExtension):
        return None
    if isinstance(op, DropIndex):
        bare = op.table.split(".", 1)[-1]
        if (op.table, op.name) in invalid_set or (bare, op.name) in invalid_set:
            return None
    tbl_label = _drift_table_label(op, ambiguous_names)
    detail = (
        f"TypeTable '{tbl_label}' has all rows missing"
        if isinstance(op, SyncTypeTable) and not op.seeds
        else repr(op)
    )
    op_sch = op.schema if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) else None
    return DriftItem(kind=op.op_kind, table=tbl_label, detail=detail, schema=op_sch)


def detect_drift(
    recorded: SchemaSnapshot,
    live: SchemaSnapshot,
    *,
    canonical_recorded: SchemaSnapshot | None = None,
) -> DriftReport:
    """Compare a recorded/desired snapshot against a live introspected snapshot."""
    eff_recorded = canonical_recorded if canonical_recorded is not None else recorded
    ops = diff_snapshots(eff_recorded, live)
    invalid_set = set(live.invalid_indexes)
    ambiguous_names = _ambiguous_table_names(recorded, live)
    items = _missing_baseline_drift_items(recorded, live, ambiguous_names)
    for op in ops:
        item = _op_to_drift_item(op, invalid_set, ambiguous_names)
        if item is not None:
            items.append(item)
    return DriftReport(
        schema=recorded.schema,
        items=tuple(items),
        has_baseline=True,
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
        recorded_hash=eff_recorded.canonical_hash(),
        live_hash=live.canonical_hash(),
    )


def _pick_rename_candidate(
    dc: ColumnSnapshot,
    cands: list[ColumnSnapshot],
) -> ColumnSnapshot | None:
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        dc_toks = {t for t in dc.name.split("_") if len(t) >= 3}
        tok_hits = [ac for ac in cands if dc_toks & {t for t in ac.name.split("_") if len(t) >= 3}]
        if len(tok_hits) == 1:
            return tok_hits[0]
    return None


def detect_potential_renames(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
) -> tuple[tuple[str, str, str], ...]:
    """Detect strict same-type + same-nullability column drop+add rename candidates."""
    cur_map = _table_key_map(current)
    des_map = _table_key_map(desired)
    multi_schema = (
        len(
            set(current.schemas)
            | set(desired.schemas)
            | {s for s, _ in cur_map}
            | {s for s, _ in des_map}
        )
        > 1
    )
    hints: list[tuple[str, str, str]] = []
    for key, cur_tbl in sorted(cur_map.items()):
        des_tbl = des_map.get(key)
        if des_tbl is None:
            continue
        tbl_label = _tbl_ref(cur_tbl, current.schema, multi_schema=multi_schema)
        cur_cols = cur_tbl.column_map()
        des_cols = des_tbl.column_map()
        dropped = [c for name, c in cur_cols.items() if name not in des_cols]
        added = [c for name, c in des_cols.items() if name not in cur_cols]
        used_added: set[str] = set()
        for dc in dropped:
            cands = [
                ac
                for ac in added
                if ac.name not in used_added
                and ac.pg_type == dc.pg_type
                and ac.nullable == dc.nullable
            ]
            match = _pick_rename_candidate(dc, cands)
            if match is not None:
                used_added.add(match.name)
                hints.append((tbl_label, dc.name, match.name))
    return tuple(hints)


__all__ = [
    "apply_rename_overrides",
    "detect_drift",
    "detect_potential_renames",
    "diff_snapshots",
    "format_rename_hints",
]
