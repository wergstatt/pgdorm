"""Declarative snapshot diffing, grant reconciliation, and drift detection."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm._compat import frozendict
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.migrate._catalog import (
    DriftItem,
    DriftReport,
    GrantSnapshot,
    IndexSnapshot,
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._diff_objects import (
    _diff_table_rls,
    diff_table_constraints,
    diff_table_indexes,
)
from pgdorm.migrate._plan._diff_tables import (
    _comment_ops_for_new_table,
    _pk_col_for_type_table,
    _rls_ops_for_new_table,
    diff_new_tables,
    diff_table_columns,
    topo_sort_tables,
)
from pgdorm.migrate._plan._ops import (
    AddForeignKey,
    AlterDefaultPrivileges,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropConstraint,
    DropIndex,
    DropTable,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    MigrationOp,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    SetComment,
    SyncTypeTable,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_objects import build_sync_type_table_diff, extension_ops
from pgdorm.migrate._plan._ops_rbac_roles import role_ops
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate.enums import ConstraintKind, GrantTargetKind

_GRANT_ALL_TABLE = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)
_GRANT_ALL_SEQ = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)


def detect_potential_renames(
    current: SchemaSnapshot, desired: SchemaSnapshot
) -> tuple[tuple[str, str, str], ...]:
    """Return `(table, old_col, new_col)` hints where a dropped & added column share PG type."""
    hints: list[tuple[str, str, str]] = []
    for tname in sorted(set(current.tables) & set(desired.tables)):
        cur_cols, des_cols = current.tables[tname].column_map(), desired.tables[tname].column_map()
        dropped = [cur_cols[n] for n in sorted(set(cur_cols) - set(des_cols))]
        added = [des_cols[n] for n in sorted(set(des_cols) - set(cur_cols))]
        used_added: set[str] = set()
        for old_c in dropped:
            matches = [
                new_c
                for new_c in added
                if new_c.name not in used_added
                and new_c.pg_type == old_c.pg_type
                and new_c.nullable == old_c.nullable
            ]
            if len(matches) == 1:
                used_added.add(matches[0].name)
                hints.append((tname, old_c.name, matches[0].name))
    return tuple(hints)


def _index_grants(
    grants: Sequence[GrantSnapshot],
) -> dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]]:
    out: dict[tuple[str, GrantTargetKind, str, str | None], set[Privilege]] = defaultdict(set)
    for g in grants:
        bucket = out[(g.role, g.target_kind, g.schema, g.table)]
        for priv in g.privileges:
            if priv is Privilege.ALL:
                bucket.update(_GRANT_ALL_TABLE if "table" in g.target_kind else _GRANT_ALL_SEQ)
            else:
                bucket.add(priv)
    return out


def _grant_op(
    kind: GrantTargetKind,
    role: str,
    sch: str,
    tbl: str | None,
    privs: tuple[Privilege, ...],
    *,
    revoke: bool,
    default_schema: str = "public",
) -> MigrationOp:
    if kind is GrantTargetKind.SCHEMA:
        return (
            RevokeSchema(schema=sch, role=role, privileges=privs)
            if revoke
            else GrantSchema(schema=sch, role=role, privileges=privs)
        )
    if kind is GrantTargetKind.TABLE:
        tref = f"{sch}.{tbl}" if sch != "public" or default_schema != "public" else (tbl or "")
        return (
            RevokeTable(table=tref, role=role, privileges=privs)
            if revoke
            else GrantTable(table=tref, role=role, privileges=privs)
        )
    if kind is GrantTargetKind.SEQUENCES:
        return (
            RevokeSchemaSequences(schema=sch, role=role, privileges=privs)
            if revoke
            else GrantSchemaSequences(schema=sch, role=role, privileges=privs)
        )
    obj_kind = (
        DefaultPrivilegeObject.TABLES
        if kind is GrantTargetKind.DEFAULT_TABLES
        else DefaultPrivilegeObject.SEQUENCES
    )
    return AlterDefaultPrivileges(
        schema=sch, role=role, object_kind=obj_kind, privileges=privs, revoke=revoke
    )


def _diff_grants(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    dropped_table_keys: set[tuple[str, str]],
) -> list[MigrationOp]:
    if not current.grants and not desired.grants:
        return []
    cur_map = _index_grants(current.grants)
    des_map = _index_grants(desired.grants)
    ops: list[MigrationOp] = []
    all_keys = sorted(
        set(cur_map) | set(des_map),
        key=lambda k: (k[0], k[1], k[2], k[3] or ""),
    )
    for role, kind, sch, tbl in all_keys:
        cur_p = cur_map.get((role, kind, sch, tbl), set())
        des_p = des_map.get((role, kind, sch, tbl), set())
        if missing := tuple(sorted(des_p - cur_p)):
            ops.append(
                _grant_op(
                    kind, role, sch, tbl, missing, revoke=False, default_schema=desired.schema
                )
            )
        if extra := tuple(sorted(cur_p - des_p)):
            if kind is GrantTargetKind.TABLE and (sch, tbl or "") in dropped_table_keys:
                continue
            ops.append(
                _grant_op(kind, role, sch, tbl, extra, revoke=True, default_schema=desired.schema)
            )
    return ops


def _diff_existing_table(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    extra_schemas: frozenset[str] = frozenset(),
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    if cur.partition_by != des.partition_by:
        rebuild_ops: list[MigrationOp] = [
            DropTable(table=tname),
            CreateTable(table=des),
            *_comment_ops_for_new_table(tname, des),
            *_rls_ops_for_new_table(tname, des),
        ]
        if (
            des.type_seeds and (pk_info := _pk_col_for_type_table(des)) is not None
        ):  # pragma: no branch
            rebuild_ops.append(
                SyncTypeTable(
                    table=des.name,
                    schema=des.schema,
                    pk_column=pk_info[0],
                    pk_pg_type=pk_info[1],
                    seeds=des.type_seeds,
                )
            )
        return rebuild_ops
    if cur.unlogged != des.unlogged:
        raise MigrationError(
            f"Table {tname!r}: changing unlogged ({cur.unlogged} -> {des.unlogged}) "
            "in place is not supported by automatic diff."
        )
    ops: list[MigrationOp] = []
    is_part = des.partition_by is not None
    des_cols = des.column_map()

    # Repair leftover invalid concurrent indexes before altering columns.
    cur_valid_indexes: list[IndexSnapshot] = []
    for idx in cur.indexes:
        if not idx.valid:
            ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        else:
            cur_valid_indexes.append(idx)

    ops.extend(
        diff_table_columns(
            tname, cur, des, schema=schema, extra_schemas=extra_schemas, canon_des=canon_des
        )
    )
    ops.extend(
        diff_table_constraints(tname, cur, des, schema=schema, canon_des=canon_des, is_part=is_part)
    )
    dropped_col_names = {c.name for c in cur.columns if c.name not in des_cols}
    ops.extend(
        diff_table_indexes(
            tname,
            cur_valid_indexes,
            des,
            dropped_col_names=dropped_col_names,
            is_part=is_part,
            schema=schema,
            extra_schemas=extra_schemas,
            canon_des=canon_des,
        )
    )
    ops.extend(
        DropColumn(table=tname, column=c.name) for c in cur.columns if c.name not in des_cols
    )
    ops.extend(
        build_sync_type_table_diff(
            tname, cur.type_seeds, des.type_seeds, _pk_col_for_type_table(des)
        )
    )
    ops.extend(_diff_table_rls(tname, cur, des, canon_des))
    if cur.comment != des.comment:
        ops.append(SetComment(table=tname, comment=des.comment))
    return ops


def _rebuilt_sibling_fk_ops(
    rebuilt_tables: set[tuple[str, str]],
    shared_table_names: list[str],
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    ops: list[MigrationOp],
    *,
    schema: str,
) -> list[MigrationOp]:
    existing_drops = {(op._table_str(), op.name) for op in ops if isinstance(op, DropConstraint)}
    existing_adds = {(op._table_str(), op.fk.name) for op in ops if isinstance(op, AddForeignKey)}
    extra: list[MigrationOp] = []
    for sib_name in shared_table_names:
        cur_sib, des_sib = current.tables[sib_name], desired.tables[sib_name]
        if cur_sib.partition_by != des_sib.partition_by:
            continue
        cur_sch, des_sch = cur_sib.schema or schema, des_sib.schema or schema
        extra.extend(
            DropConstraint(table=sib_name, name=fk.name, constraint_kind=ConstraintKind.FK)
            for fk in cur_sib.foreign_keys
            if (fk.ref_schema or cur_sch, fk.ref_table) in rebuilt_tables
            and (sib_name, fk.name) not in existing_drops
        )
        extra.extend(
            AddForeignKey(table=sib_name, fk=fk)
            for fk in des_sib.foreign_keys
            if (fk.ref_schema or des_sch, fk.ref_table) in rebuilt_tables
            and (sib_name, fk.name) not in existing_adds
        )
    return extra


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    extension_schemas: Mapping[str, str] = frozendict(),
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    existing_schemas = set(current.schemas) | {
        t.schema or current.schema for t in current.tables.values()
    }
    ops: list[MigrationOp] = [
        *role_ops(current, desired),
        *(
            CreateSchema(schema=sch, if_not_exists=True)
            for sch in sorted(desired.schemas)
            if sch != "public" and sch not in existing_schemas
        ),
    ]
    ops.extend(extension_ops(current, desired, extension_schemas=extension_schemas))
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if new_table_names:
        ops.extend(diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))

    extra_schemas = frozenset(extension_schemas.values())
    rebuilt_tables: set[tuple[str, str]] = set()
    for tname in shared_table_names:
        canon_tbl = canonical_desired.tables[tname] if canonical_desired is not None else None
        cur, des = current.tables[tname], desired.tables[tname]
        if cur.partition_by != des.partition_by:
            rebuilt_tables.add((cur.schema or schema, cur.name))
        ops.extend(
            _diff_existing_table(
                tname,
                cur,
                des,
                schema=des.schema or schema,
                extra_schemas=extra_schemas,
                canon_des=canon_tbl,
            )
        )
    if rebuilt_tables:
        ops.extend(
            _rebuilt_sibling_fk_ops(
                rebuilt_tables, shared_table_names, current, desired, ops, schema=schema
            )
        )

    dropped_table_keys: set[tuple[str, str]] = set()
    if dropped_table_names:
        drop_order, _ = topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            dtbl = current.tables[tname]
            dropped_table_keys.add((dtbl.schema or current.schema, dtbl.name))
            ops.append(DropTable(table=dtbl.name, schema=dtbl.schema))

    ops.extend(_diff_grants(current, desired, dropped_table_keys))
    return tuple(order_ops_by_dependencies(ops, schema=schema, current=current))


def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport:
    # Extensions and roles are create-only: drift is a recorded one missing live.
    tables_only = replace(live, extensions=recorded.extensions, roles=recorded.roles)
    ops = (
        *extension_ops(live, recorded),
        *role_ops(live, recorded),
        *diff_snapshots(recorded, tables_only),
    )
    bare_counts = Counter(k.rsplit(".", 1)[-1] for k in set(recorded.tables) | set(live.tables))

    def _drift_table(raw: str | None) -> str:
        bare = (raw or "").rsplit(".", 1)[-1]
        return raw if raw and bare_counts[bare] > 1 else bare

    items = [
        DriftItem(
            kind=op.op_kind,
            table=_drift_table(op.target_table),
            detail=f"Live DB differs from last recorded snapshot ({op.op_kind})",
        )
        for op in ops
        if not isinstance(op, ValidateConstraint)
        and not (isinstance(op, DropIndex) and (op._table_str(), op.name) in live.invalid_indexes)
    ]
    for tname in sorted(set(recorded.tables) & set(live.tables)):
        rec_t, live_t = recorded.tables[tname], live.tables[tname]
        dtbl = _drift_table(tname)
        if rec_t.type_seeds and not live_t.type_seeds:
            items.append(
                DriftItem(
                    kind="sync_type_table",
                    table=dtbl,
                    detail="TypeTable rows differ from last recorded snapshot (all rows missing)",
                )
            )
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
    )
