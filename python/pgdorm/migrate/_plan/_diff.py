from collections import defaultdict
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    DriftItem,
    DriftReport,
    FkSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    normalize_sql_expr,
)
from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    CreateIndex,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropTable,
    MigrationOp,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
    op_target_table,
)
from pgdorm.migrate._plan._ops_extension import extension_ops
from pgdorm.migrate._plan._order import expr_referenced_columns, order_ops_by_dependencies
from pgdorm.migrate.enums import ConstraintKind as _CK
from pgdorm.model import auto_pk_ident


def _topo_sort_tables(
    tables: dict[str, TableSnapshot],
    *,
    schema: str,
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    names = sorted(tables)
    deps: dict[str, set[str]] = {n: set() for n in names}
    fk_by_dep: dict[tuple[str, str], list[str]] = defaultdict(list)
    for name in names:
        for fk in tables[name].foreign_keys:
            ref = fk.ref_table
            if (fk.ref_schema or schema) == schema and ref != name and ref in tables:
                deps[name].add(ref)
                fk_by_dep[(name, ref)].append(fk.name)
    deferred_fks: dict[str, list[str]] = defaultdict(list)
    while True:
        sorter: TopologicalSorter[str] = TopologicalSorter({n: sorted(deps[n]) for n in names})
        try:
            sorter.prepare()
            break
        except CycleError as exc:
            path: list[str] = list(exc.args[1])
            cycle = set(path[path.index(path[-1]) : -1])
            pick = min(cycle)
            for dep in sorted(deps[pick] & cycle):
                deferred_fks[pick].extend(fk_by_dep[(pick, dep)])
                deps[pick].remove(dep)
    ordered: list[str] = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        ordered.extend(ready)
        sorter.done(*ready)
    return ordered, {k: tuple(sorted(set(v))) for k, v in deferred_fks.items()}


type _FkSig = tuple[tuple[str, ...], str, str, tuple[str, ...], str | None, bool, bool]


def _fk_sig(fk: FkSnapshot, default_schema: str) -> _FkSig:
    on_del = (fk.on_delete or "").upper() or None
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        on_del,
        fk.deferrable,
        fk.initially_deferred,
    )


def _unique_sig(uq: UniqueSnapshot) -> tuple[str, ...]:
    return uq.columns


def _check_sig(chk: CheckSnapshot) -> str:
    return (normalize_sql_expr(chk.expr_sql) or chk.expr_sql).lower()


def _temporal_sig(tc: TemporalSnapshot) -> tuple[tuple[str, ...], str, bool]:
    return (tc.columns, tc.range_column, tc.is_primary_key)


def _index_sig(idx: IndexSnapshot) -> tuple[tuple[str, ...], tuple[str, ...], bool, str | None]:
    w = normalize_sql_expr(idx.where_sql)
    return (idx.columns, idx.column_orders, idx.unique, w.lower() if w else None)


def _pk_col_for_type_table(tbl: TableSnapshot) -> tuple[str, str] | None:
    pks = [c for c in tbl.columns if c.primary_key]
    return (pks[0].name, pks[0].pg_type) if len(pks) == 1 else None  # pragma: no branch


def _diff_new_tables(new_map: dict[str, TableSnapshot], *, schema: str) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    create_order, deferred_map = _topo_sort_tables(new_map, schema=schema)
    deferred_ops: list[AddForeignKey] = []
    for tname in create_order:
        tbl = new_map[tname]
        defer_names = deferred_map.get(tname, ())
        ops.append(CreateTable(table=tbl, defer_fks=defer_names))
        if defer_names:
            defer_set = set(defer_names)
            for fk in tbl.foreign_keys:
                if fk.name in defer_set:
                    deferred_ops.append(AddForeignKey(table=tname, fk=fk))
        if tbl.type_seeds:
            pk_info = _pk_col_for_type_table(tbl)
            if pk_info is not None:  # pragma: no branch - TypeTable always has a PK
                ops.append(
                    SyncTypeTable(
                        table=tname,
                        pk_column=pk_info[0],
                        pk_pg_type=pk_info[1],
                        seeds=tbl.type_seeds,
                    )
                )
    ops.extend(deferred_ops)
    return ops


def _diff_column_identity_and_default(
    tname: str, old: ColumnSnapshot, col: ColumnSnapshot, cmp_col: ColumnSnapshot
) -> list[MigrationOp]:
    if col.server_managed and not col.identity and col.default_sql is None:
        return []
    ops: list[MigrationOp] = []
    if not old.identity and col.identity:
        if old.default_sql is not None:
            ops.append(DropColumnDefault(table=tname, column=col.name))
        ops.append(AddColumnIdentity(table=tname, column=col.name))
    elif old.identity and not col.identity:
        ops.append(DropColumnIdentity(table=tname, column=col.name))
    if old.default_sql != cmp_col.default_sql and not col.identity and col.generated_expr is None:
        op: MigrationOp = (
            DropColumnDefault(table=tname, column=col.name)
            if col.default_sql is None
            else SetColumnDefault(table=tname, column=col.name, default_sql=col.default_sql)
        )
        ops.append(op)
    return ops


def _diff_table_columns(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_cols = cur.column_map()
    canon_cols = canon_des.column_map() if canon_des is not None else None
    deferred_generated_cols = []
    for col in des.columns:
        if col.name not in cur_cols:
            if col.generated_expr is not None:
                deferred_generated_cols.append(col)
            else:
                ops.append(AddColumn(table=tname, column=col))

    altered_type_cols: set[str] = set()
    for col in des.columns:
        old = cur_cols.get(col.name)
        if old is None:
            continue
        if old.generated_expr is None and col.generated_expr is None and old.pg_type != col.pg_type:
            altered_type_cols.add(col.name)

    cur_col_names = set(cur_cols)
    for col in des.columns:
        old = cur_cols.get(col.name)
        if old is None:
            continue
        cmp_col = canon_cols[col.name] if canon_cols is not None else col

        # Generated column drift (F6): same storage mode -> SET EXPRESSION AS;
        # storage-mode, generated<->regular flip, or referenced column type change -> Drop + Add.
        old_gen_norm = (normalize_sql_expr(old.generated_expr) or "").lower() or None
        des_gen_norm = (normalize_sql_expr(cmp_col.generated_expr) or "").lower() or None
        gen_depends_on_altered = old.generated_expr is not None and bool(
            expr_referenced_columns(old.generated_expr, cur_col_names) & altered_type_cols
        )
        if (
            old_gen_norm != des_gen_norm
            or old.generated_stored != col.generated_stored
            or gen_depends_on_altered
        ):
            if (
                old.generated_expr is not None
                and col.generated_expr is not None
                and old.generated_stored == col.generated_stored
                and not gen_depends_on_altered
            ):
                ops.append(
                    AlterColumnExpression(
                        table=tname,
                        column=col.name,
                        old_expr=old.generated_expr,
                        new_expr=col.generated_expr,
                        stored=col.generated_stored,
                    )
                )
            else:
                ops.append(DropColumn(table=tname, column=col.name))
                ops.append(AddColumn(table=tname, column=col))
                continue

        if old.pg_type != col.pg_type:
            ops.append(
                AlterColumnType(
                    table=tname, column=col.name, old_type=old.pg_type, new_type=col.pg_type
                )
            )
        ops.extend(_diff_column_identity_and_default(tname, old, col, cmp_col))
        if old.nullable and not col.nullable:
            ops.append(
                SetNotNull(table=tname, column=col.name, constraint_name=col.not_null_constraint)
            )
        elif not old.nullable and col.nullable:
            ops.append(DropNotNull(table=tname, column=col.name))
        elif (
            not old.nullable
            and not col.nullable
            and not old.not_null_validated
            and old.not_null_constraint
        ):
            ops.append(ValidateConstraint(table=tname, name=old.not_null_constraint))

    for col in deferred_generated_cols:
        ops.append(AddColumn(table=tname, column=col))
    return ops


def _diff_table_constraints(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
    is_part: bool = False,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    preserved = frozenset(des.preserved_constraints)
    has_temporal_pk = any(tc.is_primary_key for tc in cur.temporal_constraints) or any(
        tc.is_primary_key for tc in des.temporal_constraints
    )
    if not has_temporal_pk:
        cur_pk = cur.pk_columns()
        des_pk = des.pk_columns()
        if cur_pk != des_pk:
            if cur_pk:
                pk_name = cur.primary_key_name or clamp_pg_ident(f"{tname}_pkey")
                if pk_name not in preserved:
                    ops.append(DropConstraint(table=tname, name=pk_name, constraint_kind=_CK.PK))
            if des_pk:
                new_pk_name = des.primary_key_name or auto_pk_ident(tname, des_pk)
                ops.append(AddPrimaryKey(table=tname, name=new_pk_name, columns=des_pk))

    cur_fk_by_sig = {_fk_sig(f, schema): f for f in cur.foreign_keys}
    des_fk_by_sig = {_fk_sig(f, schema): f for f in des.foreign_keys}
    for fk_sig, fk in cur_fk_by_sig.items():
        if fk_sig not in des_fk_by_sig:
            if fk.name not in preserved:
                ops.append(DropConstraint(table=tname, name=fk.name, constraint_kind=_CK.FK))
        elif not fk.validated:
            ops.append(ValidateConstraint(table=tname, name=fk.name))
    for fk_sig, fk in des_fk_by_sig.items():
        if fk_sig not in cur_fk_by_sig:
            ops.append(AddForeignKey(table=tname, fk=fk))

    cur_uq_by_sig = {_unique_sig(u): u for u in cur.unique_constraints}
    des_uq_by_sig = {_unique_sig(u): u for u in des.unique_constraints}
    for uq_sig, uq in cur_uq_by_sig.items():
        if uq_sig not in des_uq_by_sig and uq.name not in preserved:
            ops.append(DropConstraint(table=tname, name=uq.name, constraint_kind=_CK.UNIQUE))
    for uq_sig, uq in des_uq_by_sig.items():
        if uq_sig not in cur_uq_by_sig:
            ops.append(AddUnique(table=tname, unique=uq, transactional_only=is_part))

    # Match CHECKs by name first so expression edits with a stable name (including STI
    # auto-generated `chk_<table>_<disc>_variants`) always emit DropConstraint + AddCheck (F5).
    cur_chk_by_name = {c.name: c for c in cur.checks}
    des_chk_by_name = {c.name: c for c in des.checks}
    canon_chk_by_name = {c.name: c for c in (canon_des or des).checks}
    matched_cur: set[str] = set()
    matched_des: set[str] = set()
    for name, cur_chk in cur_chk_by_name.items():
        if name in des_chk_by_name:
            des_chk = des_chk_by_name[name]
            cmp_chk = canon_chk_by_name[name]
            matched_cur.add(name)
            matched_des.add(name)
            if _check_sig(cur_chk) not in (_check_sig(des_chk), _check_sig(cmp_chk)):
                ops.append(DropConstraint(table=tname, name=name, constraint_kind=_CK.CHECK))
                ops.append(AddCheck(table=tname, check=des_chk))
            elif not cur_chk.validated:
                ops.append(ValidateConstraint(table=tname, name=name))
    rem_cur = [c for c in cur.checks if c.name not in matched_cur]
    rem_des = [c for c in des.checks if c.name not in matched_des]
    rem_des_sigs = {_check_sig(c) for c in rem_des} | {
        _check_sig(canon_chk_by_name[c.name]) for c in rem_des
    }
    rem_cur_sigs = {_check_sig(c) for c in rem_cur}
    for chk in rem_cur:
        if _check_sig(chk) not in rem_des_sigs:
            if chk.name not in preserved:
                ops.append(DropConstraint(table=tname, name=chk.name, constraint_kind=_CK.CHECK))
        elif not chk.validated:
            ops.append(ValidateConstraint(table=tname, name=chk.name))
    for chk in rem_des:
        if not ({_check_sig(chk), _check_sig(canon_chk_by_name[chk.name])} & rem_cur_sigs):
            ops.append(AddCheck(table=tname, check=chk))

    # Temporal constraints diff (E11)
    cur_tc_by_sig = {_temporal_sig(t): t for t in cur.temporal_constraints}
    des_tc_by_sig = {_temporal_sig(t): t for t in des.temporal_constraints}
    for tc_sig, tc in cur_tc_by_sig.items():
        if tc_sig not in des_tc_by_sig and tc.name not in preserved:
            ops.append(DropConstraint(table=tname, name=tc.name, constraint_kind=_CK.TEMPORAL))
    for tc_sig, tc in des_tc_by_sig.items():
        if tc_sig not in cur_tc_by_sig:
            ops.append(AddTemporalConstraint(table=tname, temporal=tc))
    return ops


def _diff_table_indexes(
    tname: str,
    cur_valid_indexes: list[IndexSnapshot],
    des: TableSnapshot,
    *,
    dropped_col_names: set[str],
    is_part: bool,
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_idx_by_sig = {_index_sig(i): i for i in cur_valid_indexes}
    des_idx_by_sig = {_index_sig(i): i for i in des.indexes}
    for sig, idx in cur_idx_by_sig.items():
        if sig not in des_idx_by_sig and not (set(idx.columns) & dropped_col_names):
            ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
    for sig, idx in des_idx_by_sig.items():
        if sig not in cur_idx_by_sig:
            ops.append(CreateIndex(table=tname, index=idx, partitioned=is_part))
    return ops


def _diff_table_seeds(tname: str, cur: TableSnapshot, des: TableSnapshot) -> list[MigrationOp]:
    if not des.type_seeds or des.type_seeds == cur.type_seeds:
        return []
    pk_info = _pk_col_for_type_table(des)
    if pk_info is None:  # pragma: no cover - TypeTable always has a PK
        return []
    return [
        SyncTypeTable(
            table=tname,
            pk_column=pk_info[0],
            pk_pg_type=pk_info[1],
            seeds=des.type_seeds,
        )
    ]


def _diff_existing_table(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
) -> list[MigrationOp]:
    if cur.partition_by != des.partition_by:
        return [DropTable(table=tname), CreateTable(table=des)]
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

    ops.extend(_diff_table_columns(tname, cur, des, canon_des=canon_des))
    ops.extend(
        _diff_table_constraints(
            tname, cur, des, schema=schema, canon_des=canon_des, is_part=is_part
        )
    )
    dropped_col_names = {c.name for c in cur.columns if c.name not in des_cols}
    ops.extend(
        _diff_table_indexes(
            tname,
            cur_valid_indexes,
            des,
            dropped_col_names=dropped_col_names,
            is_part=is_part,
        )
    )
    for col in cur.columns:
        if col.name not in des_cols:
            ops.append(DropColumn(table=tname, column=col.name))
    ops.extend(_diff_table_seeds(tname, cur, des))
    return ops


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    ops: list[MigrationOp] = [*extension_ops(current, desired)]
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if new_table_names:
        ops.extend(_diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))

    for tname in shared_table_names:
        canon_tbl = canonical_desired.tables[tname] if canonical_desired is not None else None
        cur, des = current.tables[tname], desired.tables[tname]
        ops.extend(_diff_existing_table(tname, cur, des, schema=schema, canon_des=canon_tbl))

    if dropped_table_names:
        drop_order, _ = _topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            ops.append(DropTable(table=tname))

    return tuple(order_ops_by_dependencies(ops, schema=schema, current=current))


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


def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport:
    # Extensions are create-only: drift is a recorded extension missing live, never an extra one.
    tables_only = replace(live, extensions=recorded.extensions)
    ops = (*extension_ops(live, recorded), *diff_snapshots(recorded, tables_only))
    items: list[DriftItem] = []
    for op in ops:
        if isinstance(op, ValidateConstraint) or (
            isinstance(op, DropIndex) and (op.table, op.name) in live.invalid_indexes
        ):
            continue
        detail = f"Live DB differs from last recorded snapshot ({op.op_kind})"
        items.append(DriftItem(kind=op.op_kind, table=op_target_table(op) or "", detail=detail))
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
    )
