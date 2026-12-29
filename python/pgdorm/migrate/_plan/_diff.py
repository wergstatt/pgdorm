"""Schema-level diffing, drift detection, and column rename hint helpers."""

from collections.abc import Mapping

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    DriftItem,
    DriftReport,
    HasSchemaAttr,
    HasTargetTableAttr,
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
    canonicalize_sql_expr_for_hash,
    canonicalize_type_for_compare,
    normalize_collation,
    normalize_storage_param_value,
)
from pgdorm.migrate._plan._diff_constraints import (
    _diff_checks,
    _diff_fks,
    _diff_indexes,
    _diff_uniques_temporals_excludes,
)
from pgdorm.migrate._plan._diff_rbac import (
    _diff_pk_and_seeds,
    _diff_rls_and_policies,
    _diff_roles_and_grants,
)
from pgdorm.migrate._plan._op_base import PlanOp, extract_referenced_cols
from pgdorm.migrate._plan._ops_col_alter import (
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropNotNull,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn
from pgdorm.migrate._plan._ops_constraints import AddForeignKey
from pgdorm.migrate._plan._ops_constraints_misc import (
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_data import SyncTypeTable
from pgdorm.migrate._plan._ops_ext_coll import CreateExtension
from pgdorm.migrate._plan._ops_index import DropIndex
from pgdorm.migrate._plan._ops_maint import SetComment
from pgdorm.migrate._plan._ops_policy import CreatePolicy, EnableRls
from pgdorm.migrate._plan._ops_rbac import (
    AlterDefaultPrivileges,
    CreateRole,
    GrantRole,
    GrantSchema,
    UnmanageRole,
)
from pgdorm.migrate._plan._ops_rbac_grants import GrantSchemaSequences, GrantTable
from pgdorm.migrate._plan._ops_table import (
    AlterTableStorageParams,
    CreateSchema,
    CreateTable,
    DropTable,
)
from pgdorm.migrate._plan._ops_triggers import SetAppendOnly
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate.enums import ConstraintKind


def _tbl_ref(tbl: TableSnapshot, default_schema: str, *, multi_schema: bool) -> str:
    sch = tbl.schema or default_schema
    return (
        f"{sch}.{tbl.name}"
        if (multi_schema or (tbl.schema and tbl.schema != default_schema))
        else tbl.name
    )


def _diff_generated_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    type_changed: bool,
) -> tuple[list[PlanOp], bool]:
    if (
        (cur_c.generated_expr is None) != (des_c.generated_expr is None)
        or cur_c.generated_stored != des_c.generated_stored
        or type_changed
    ):
        ops: list[PlanOp] = [
            DropColumn(table=tref, column=cur_c.name),
            AddColumn(table=tref, column=des_c),
        ]
        if des_c.comment is not None:
            ops.append(SetComment(table=tref, column=cur_c.name, comment=des_c.comment))
        return ops, True
    cur_g = canonicalize_sql_expr_for_hash(cur_c.generated_expr)
    des_g = canonicalize_sql_expr_for_hash(des_c.generated_expr)
    can_g = canonicalize_sql_expr_for_hash(canon_c.generated_expr) if canon_c else None
    if cur_g != des_g and (can_g is None or cur_g != can_g):
        return [
            AlterColumnExpression(
                table=tref,
                column=cur_c.name,
                old_expr=cur_c.generated_expr,
                new_expr=des_c.generated_expr or "",
                stored=des_c.generated_stored,
            )
        ], False
    return [], False


def _diff_regular_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    type_changed: bool,
) -> list[PlanOp]:
    ops: list[PlanOp] = []
    if type_changed:
        ops.append(
            AlterColumnType(
                table=tref, column=cur_c.name, old_type=cur_c.pg_type, new_type=des_c.pg_type
            )
        )
    if des_c.server_managed and des_c.default_sql is None:
        return ops
    cur_d = canonicalize_sql_expr_for_hash(cur_c.default_sql)
    des_d = canonicalize_sql_expr_for_hash(des_c.default_sql)
    can_d = canonicalize_sql_expr_for_hash(canon_c.default_sql) if canon_c else None
    if cur_d != des_d and (can_d is None or cur_d != can_d):
        if des_c.default_sql is None:
            ops.append(DropColumnDefault(table=tref, column=cur_c.name))
        else:
            if type_changed and cur_c.default_sql is not None:
                ops.append(DropColumnDefault(table=tref, column=cur_c.name))
            ops.append(
                SetColumnDefault(table=tref, column=cur_c.name, default_sql=des_c.default_sql)
            )
    return ops


def _diff_column(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    *,
    canon_c: ColumnSnapshot | None,
    table_schema: str,
    extensions: tuple[str, ...],
) -> list[PlanOp]:
    if cur_c.identity != des_c.identity:
        raise MigrationError(
            f"Unsupported in-place change: changing identity on '{tref}.{cur_c.name}'"
        )
    if normalize_collation(cur_c.collation, table_schema=table_schema) != normalize_collation(
        des_c.collation, table_schema=table_schema
    ):
        raise MigrationError(
            f"Unsupported in-place change: changing collation on '{tref}.{cur_c.name}'"
        )
    cur_t = canonicalize_type_for_compare(
        cur_c.pg_type, table_schema=table_schema, extensions=extensions
    )
    des_t = canonicalize_type_for_compare(
        des_c.pg_type, table_schema=table_schema, extensions=extensions
    )
    type_changed = cur_t != des_t
    if cur_c.generated_expr is not None or des_c.generated_expr is not None:
        ops, replaced = _diff_generated_column(
            tref, cur_c, des_c, canon_c=canon_c, type_changed=type_changed
        )
        if replaced:
            return ops
    else:
        ops = _diff_regular_column(tref, cur_c, des_c, canon_c=canon_c, type_changed=type_changed)
    _diff_col_nullability_and_comment(tref, cur_c, des_c, ops)
    return ops


def _is_auto_nn_alias(tref: str, col_name: str, a: str, b: str) -> bool:
    auto_pg = f"{tref.rsplit('.', maxsplit=1)[-1]}_{col_name}_not_null"
    return (a == auto_pg and b.startswith("nn__")) or (b == auto_pg and a.startswith("nn__"))


def _diff_col_nullability_and_comment(
    tref: str,
    cur_c: ColumnSnapshot,
    des_c: ColumnSnapshot,
    ops: list[PlanOp],
) -> None:
    if cur_c.nullable and not des_c.nullable:
        ops.append(
            SetNotNull(table=tref, column=cur_c.name, constraint_name=des_c.not_null_constraint)
        )
    elif not cur_c.nullable and des_c.nullable:
        ops.append(DropNotNull(table=tref, column=cur_c.name))
    elif not cur_c.nullable and not des_c.nullable:
        if cur_c.not_null_constraint and not cur_c.not_null_validated and des_c.not_null_validated:
            ops.append(ValidateConstraint(table=tref, name=cur_c.not_null_constraint))
        if (
            cur_c.not_null_constraint
            and des_c.not_null_constraint
            and cur_c.not_null_constraint != des_c.not_null_constraint
            and not _is_auto_nn_alias(
                tref, cur_c.name, cur_c.not_null_constraint, des_c.not_null_constraint
            )
        ):
            ops.append(
                RenameConstraint(
                    table=tref,
                    old_name=cur_c.not_null_constraint,
                    new_name=des_c.not_null_constraint,
                )
            )
    if cur_c.comment != des_c.comment:
        ops.append(SetComment(table=tref, column=cur_c.name, comment=des_c.comment))


def _recreate_dependent_generated_cols(
    tref: str,
    cur_cols: Mapping[str, ColumnSnapshot],
    des_cols: Mapping[str, ColumnSnapshot],
    ops: list[PlanOp],
) -> None:
    altered_cols = {op.column for op in ops if isinstance(op, AlterColumnType)}
    if not altered_cols:
        return
    already_dropped = {op.column for op in ops if isinstance(op, DropColumn)}
    known = set(cur_cols)
    for cname, cur_c in cur_cols.items():
        if cname in already_dropped or cur_c.generated_expr is None or cname not in des_cols:
            continue
        if extract_referenced_cols(cur_c.generated_expr, known) & altered_cols:
            ops[:] = [
                op
                for op in ops
                if not (isinstance(op, AlterColumnExpression) and op.column == cname)
            ]
            des_c = des_cols[cname]
            ops.append(DropColumn(table=tref, column=cname))
            ops.append(AddColumn(table=tref, column=des_c))
            if des_c.comment is not None:
                ops.append(SetComment(table=tref, column=cname, comment=des_c.comment))


def _diff_storage_params(tref: str, cur: TableSnapshot, des: TableSnapshot) -> list[PlanOp]:
    cur_sp = {k.lower(): normalize_storage_param_value(v) for k, v in cur.storage_params}
    des_sp_raw = {k.lower(): v for k, v in des.storage_params}
    des_sp = {k: normalize_storage_param_value(v) for k, v in des_sp_raw.items()}
    if cur_sp == des_sp:
        return []
    to_set = tuple(sorted((k, des_sp_raw[k]) for k, v in des_sp.items() if cur_sp.get(k) != v))
    to_reset = tuple(sorted(k for k in cur_sp if k not in des_sp))
    return [AlterTableStorageParams(table=tref, set_params=to_set, reset_params=to_reset)]


def diff_existing_table(
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    canon_des: TableSnapshot | None,
    default_schema: str,
    multi_schema: bool,
    extensions: tuple[str, ...],
) -> list[PlanOp]:
    """Diff two snapshots of the same existing table into typed `MigrationOp`s."""
    tref = _tbl_ref(des, default_schema, multi_schema=multi_schema)
    if cur.unlogged != des.unlogged:
        raise MigrationError(f"Unsupported in-place change: changing unlogged on '{tref}'")
    table_schema = des.schema or default_schema
    ops: list[PlanOp] = []

    cur_cols = cur.column_map()
    des_cols = des.column_map()
    can_cols = canon_des.column_map() if canon_des else {}
    for cname, d_col in des_cols.items():
        if cname not in cur_cols:
            ops.append(AddColumn(table=tref, column=d_col))
            if d_col.comment is not None:
                ops.append(SetComment(table=tref, column=cname, comment=d_col.comment))
        else:
            ops.extend(
                _diff_column(
                    tref,
                    cur_cols[cname],
                    d_col,
                    canon_c=can_cols.get(cname),
                    table_schema=table_schema,
                    extensions=extensions,
                )
            )
    for cname in cur_cols:
        if cname not in des_cols:
            ops.append(DropColumn(table=tref, column=cname))

    _recreate_dependent_generated_cols(tref, cur_cols, des_cols, ops)

    ops.extend(_diff_pk_and_seeds(tref, cur, des))
    ops.extend(_diff_fks(tref, cur, des, default_schema))
    ops.extend(_diff_uniques_temporals_excludes(tref, cur, des, canon_des))
    ops.extend(_diff_checks(tref, cur, des, canon_des))
    ops.extend(_diff_indexes(tref, cur, des, canon_des, table_schema))
    ops.extend(_diff_rls_and_policies(tref, cur, des, canon_des))
    ops.extend(_diff_storage_params(tref, cur, des))
    if cur.append_only != des.append_only:
        ops.append(SetAppendOnly(table=tref, enabled=des.append_only))
    if cur.comment != des.comment:
        ops.append(SetComment(table=tref, comment=des.comment))
    return ops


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
    raw_tbl = op.target_table if isinstance(op, HasTargetTableAttr) else None
    if not isinstance(raw_tbl, str) or not raw_tbl:
        return ""
    bare = raw_tbl.split(".", 1)[-1]
    return raw_tbl if bare in ambiguous_names else bare


def _format_leftover_role_priv(op: PlanOp, recorded_roles: set[str]) -> str | None:
    msg: str | None = None
    if isinstance(op, GrantRole):
        if op.role not in recorded_roles or op.grantee not in recorded_roles:
            msg = f"Role '{op.grantee}' still has membership in role '{op.role}'"
    elif isinstance(op, GrantSchema) and op.role not in recorded_roles:
        privs = ", ".join(p.value for p in op.privileges)
        msg = f"Role '{op.role}' still has {privs} on schema '{op.schema}'"
    elif isinstance(op, GrantTable) and op.role not in recorded_roles:
        privs = ", ".join(p.value for p in op.privileges)
        cols = f" ({', '.join(op.columns)})" if op.columns else ""
        msg = f"Role '{op.role}' still has {privs}{cols} on table '{op.table}'"
    elif isinstance(op, GrantSchemaSequences) and op.role not in recorded_roles:
        privs = ", ".join(p.value for p in op.privileges)
        msg = f"Role '{op.role}' still has {privs} on sequences in schema '{op.schema}'"
    elif isinstance(op, AlterDefaultPrivileges) and not op.revoke and op.role not in recorded_roles:
        privs = ", ".join(p.value for p in op.privileges)
        msg = (
            f"Role '{op.role}' still has default {privs} on {op.object_kind.value.lower()} "
            f"in schema '{op.schema}'"
        )
    return msg


def _op_to_drift_item(
    op: PlanOp,
    invalid_set: set[tuple[str, str]],
    ambiguous_names: set[str],
    recorded_roles: set[str],
) -> DriftItem | None:
    if isinstance(op, (CreateExtension, CreateRole, UnmanageRole)):
        return None
    if isinstance(op, DropIndex):
        bare = op.table.split(".", 1)[-1]
        if (op.table, op.name) in invalid_set or (bare, op.name) in invalid_set:
            return None
    tbl_label = _drift_table_label(op, ambiguous_names)
    leftover = _format_leftover_role_priv(op, recorded_roles)
    detail = leftover if leftover is not None else repr(op)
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
    recorded_roles = {r.name for r in eff_recorded.roles}
    items = _missing_baseline_drift_items(recorded, live, ambiguous_names)
    for op in ops:
        item = _op_to_drift_item(op, invalid_set, ambiguous_names, recorded_roles)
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
