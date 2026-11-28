from collections import defaultdict
from dataclasses import replace

from pgdorm.migrate._models import (
    CheckSnapshot,
    DriftItem,
    DriftReport,
    FkSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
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


def _topo_sort_tables(
    tables: dict[str, TableSnapshot],
    *,
    schema: str,
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    """Topologically order tables by same-schema FK dependencies; defer cycle-closing FKs."""
    names = sorted(tables)
    in_set = set(names)
    deps: dict[str, set[str]] = {n: set() for n in names}
    fk_by_dep: dict[tuple[str, str], list[str]] = defaultdict(list)

    for name in names:
        for fk in tables[name].foreign_keys:
            ref_schema = fk.ref_schema or schema
            if ref_schema == schema and fk.ref_table != name and fk.ref_table in in_set:
                deps[name].add(fk.ref_table)
                fk_by_dep[(name, fk.ref_table)].append(fk.name)

    ordered: list[str] = []
    deferred_fks: dict[str, list[str]] = defaultdict(list)
    remaining = set(names)

    while remaining:
        ready = sorted(n for n in remaining if not (deps[n] & remaining))
        if ready:
            for n in ready:
                ordered.append(n)
                remaining.remove(n)
            continue
        # Break cycle deterministically: pick lexicographically first table and defer its back-FKs.
        pick = min(remaining)
        for dep in sorted(deps[pick] & remaining):
            deferred_fks[pick].extend(fk_by_dep[(pick, dep)])
        ordered.append(pick)
        remaining.remove(pick)

    return ordered, {k: tuple(sorted(set(v))) for k, v in deferred_fks.items()}


def _fk_sig(
    fk: FkSnapshot, default_schema: str
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str | None]:
    return (
        fk.columns,
        fk.ref_schema or default_schema,
        fk.ref_table,
        fk.ref_columns,
        (fk.on_delete or "").upper() or None,
    )


def _unique_sig(uq: UniqueSnapshot) -> tuple[str, ...]:
    return uq.columns


def _check_sig(chk: CheckSnapshot) -> str:
    return (normalize_sql_expr(chk.expr_sql) or chk.expr_sql).lower()


def _temporal_sig(tc: TemporalSnapshot) -> tuple[tuple[str, ...], str, bool]:
    return (tc.columns, tc.range_column, tc.is_primary_key)


def _index_sig(idx: IndexSnapshot) -> tuple[tuple[str, ...], bool, str | None]:
    where_norm = normalize_sql_expr(idx.where_sql)
    return (idx.columns, idx.unique, where_norm.lower() if where_norm else None)


def _pk_col_for_type_table(tbl: TableSnapshot) -> tuple[str, str] | None:
    pks = [c for c in tbl.columns if c.primary_key]
    if len(pks) == 1:  # pragma: no branch - TypeTable always has a single-column PK
        return pks[0].name, pks[0].pg_type
    return None  # pragma: no cover - TypeTable always has a single-column PK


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

    for col in des.columns:
        old = cur_cols.get(col.name)
        if old is None:
            continue
        cmp_col = canon_cols[col.name] if canon_cols is not None else col

        # Generated column drift (F6): same storage mode -> PG 17/18 SET EXPRESSION AS;
        # storage-mode or generated<->regular flip -> DropColumn + AddColumn.
        old_gen_norm = (normalize_sql_expr(old.generated_expr) or "").lower() or None
        des_gen_norm = (normalize_sql_expr(cmp_col.generated_expr) or "").lower() or None
        if old_gen_norm != des_gen_norm or old.generated_stored != col.generated_stored:
            if (
                old.generated_expr is not None
                and col.generated_expr is not None
                and old.generated_stored == col.generated_stored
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
                    table=tname,
                    column=col.name,
                    old_type=old.pg_type,
                    new_type=col.pg_type,
                )
            )
        if not old.identity and col.identity:
            if old.default_sql is not None:
                ops.append(DropColumnDefault(table=tname, column=col.name))
            ops.append(AddColumnIdentity(table=tname, column=col.name))
        elif old.identity and not col.identity:
            ops.append(DropColumnIdentity(table=tname, column=col.name))
        if (
            old.default_sql != cmp_col.default_sql
            and not col.identity
            and col.generated_expr is None
        ):
            if col.default_sql is None:
                ops.append(DropColumnDefault(table=tname, column=col.name))
            else:
                ops.append(
                    SetColumnDefault(table=tname, column=col.name, default_sql=col.default_sql)
                )
        if old.nullable and not col.nullable:
            ops.append(
                SetNotNull(
                    table=tname,
                    column=col.name,
                    constraint_name=col.not_null_constraint,
                )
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
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_fk_by_sig = {_fk_sig(f, schema): f for f in cur.foreign_keys}
    des_fk_by_sig = {_fk_sig(f, schema): f for f in des.foreign_keys}
    for fk_sig, fk in cur_fk_by_sig.items():
        if fk_sig not in des_fk_by_sig:
            ops.append(DropConstraint(table=tname, name=fk.name))
        elif not fk.validated:
            ops.append(ValidateConstraint(table=tname, name=fk.name))
    for fk_sig, fk in des_fk_by_sig.items():
        if fk_sig not in cur_fk_by_sig:
            ops.append(AddForeignKey(table=tname, fk=fk))

    cur_uq_by_sig = {_unique_sig(u): u for u in cur.unique_constraints}
    des_uq_by_sig = {_unique_sig(u): u for u in des.unique_constraints}
    for uq_sig, uq in cur_uq_by_sig.items():
        if uq_sig not in des_uq_by_sig:
            ops.append(DropConstraint(table=tname, name=uq.name))
    for uq_sig, uq in des_uq_by_sig.items():
        if uq_sig not in cur_uq_by_sig:
            ops.append(AddUnique(table=tname, unique=uq))

    # Match CHECKs by name first so expression edits with a stable name (including STI
    # auto-generated `chk_<table>_<disc>_variants`) always emit DropConstraint + AddCheck (F5).
    cur_chk_by_name = {c.name: c for c in cur.checks}
    des_chk_by_name = {c.name: c for c in des.checks}
    canon_chk_by_name = {
        c.name: c for c in (canon_des.checks if canon_des is not None else des.checks)
    }
    matched_cur: set[str] = set()
    matched_des: set[str] = set()
    for name, cur_chk in cur_chk_by_name.items():
        if name in des_chk_by_name:
            des_chk = des_chk_by_name[name]
            cmp_chk = canon_chk_by_name[name]
            matched_cur.add(name)
            matched_des.add(name)
            if _check_sig(cur_chk) != _check_sig(cmp_chk):
                ops.append(DropConstraint(table=tname, name=name))
                ops.append(AddCheck(table=tname, check=des_chk))
            elif not cur_chk.validated:
                ops.append(ValidateConstraint(table=tname, name=name))
    rem_cur = [c for c in cur.checks if c.name not in matched_cur]
    rem_des = [c for c in des.checks if c.name not in matched_des]
    rem_des_sigs = {_check_sig(canon_chk_by_name[c.name]) for c in rem_des}
    rem_cur_sigs = {_check_sig(c) for c in rem_cur}
    for chk in rem_cur:
        if _check_sig(chk) not in rem_des_sigs:
            ops.append(DropConstraint(table=tname, name=chk.name))
        elif not chk.validated:
            ops.append(ValidateConstraint(table=tname, name=chk.name))
    for chk in rem_des:
        if _check_sig(canon_chk_by_name[chk.name]) not in rem_cur_sigs:
            ops.append(AddCheck(table=tname, check=chk))

    # Temporal constraints diff (E11)
    cur_tc_by_sig = {_temporal_sig(t): t for t in cur.temporal_constraints}
    des_tc_by_sig = {_temporal_sig(t): t for t in des.temporal_constraints}
    for tc_sig, tc in cur_tc_by_sig.items():
        if tc_sig not in des_tc_by_sig:
            ops.append(DropConstraint(table=tname, name=tc.name))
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
    ops.extend(_diff_table_constraints(tname, cur, des, schema=schema, canon_des=canon_des))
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


type _ResourceKey = tuple[str, ...]


def _op_provides(op: MigrationOp, schema: str) -> set[_ResourceKey]:
    match op:
        case CreateTable(table=tbl):
            out: set[_ResourceKey] = {("table", schema, tbl.name)}
            for c in tbl.columns:
                out.add(("col", schema, tbl.name, c.name))
            pk_cols = tuple(c.name for c in tbl.columns if c.primary_key)
            if pk_cols:
                out.add(("unique", schema, tbl.name, *pk_cols))
            for uq in tbl.unique_constraints:
                out.add(("unique", schema, tbl.name, *uq.columns))
            return out
        case AddColumn(table=t, column=col):
            return {("col", schema, t, col.name)}
        case AddUnique(table=t, unique=uq):
            return {("unique", schema, t, *uq.columns)}
        case DropConstraint(table=t, name=name):
            return {("constraint_dropped", schema, t, name)}
        case DropColumn(table=t, column=col):
            return {("col_dropped", schema, t, col)}
        case DropTable(table=t):
            return {("table_dropped", schema, t)}
        case _:
            return set()


def _op_requires(op: MigrationOp, schema: str) -> set[_ResourceKey]:
    match op:
        case CreateTable(table=tbl, defer_fks=defer):
            defer_set = set(defer)
            req: set[_ResourceKey] = {("table_dropped", schema, tbl.name)}
            for fk in tbl.foreign_keys:
                if fk.name in defer_set:
                    continue
                rs = fk.ref_schema or schema
                if rs == schema and fk.ref_table == tbl.name:
                    continue
                req.add(("table", rs, fk.ref_table))
                for rc in fk.ref_columns:
                    req.add(("col", rs, fk.ref_table, rc))
                req.add(("unique", rs, fk.ref_table, *fk.ref_columns))
            return req
        case AddColumn(table=t, column=col):
            return {("table", schema, t), ("col_dropped", schema, t, col.name)}
        case AddUnique(table=t, unique=uq):
            req = {("table", schema, t), ("constraint_dropped", schema, t, uq.name)}
            for c in uq.columns:
                req.add(("col", schema, t, c))
            return req
        case AddCheck(table=t, check=chk):
            return {("table", schema, t), ("constraint_dropped", schema, t, chk.name)}
        case AddForeignKey(table=t, fk=fk):
            rs = fk.ref_schema or schema
            req = {
                ("table", schema, t),
                ("table", rs, fk.ref_table),
                ("constraint_dropped", schema, t, fk.name),
                ("unique", rs, fk.ref_table, *fk.ref_columns),
            }
            for c in fk.columns:
                req.add(("col", schema, t, c))
            for rc in fk.ref_columns:
                req.add(("col", rs, fk.ref_table, rc))
            return req
        case _:
            return set()


def _defer_cross_op_fks(ops: list[MigrationOp], *, schema: str) -> list[MigrationOp]:
    """Defer inline FKs on new tables that target columns/UNIQUEs added to existing tables."""
    added_cols = {(schema, op.table, op.column.name) for op in ops if isinstance(op, AddColumn)}
    added_uniques = {
        (schema, op.table, op.unique.columns) for op in ops if isinstance(op, AddUnique)
    }
    if not added_cols and not added_uniques:
        return ops

    out: list[MigrationOp] = []
    extra_fks: list[AddForeignKey] = []
    for op in ops:
        if isinstance(op, CreateTable):
            defer_set = set(op.defer_fks)
            newly_deferred: list[str] = []
            for fk in op.table.foreign_keys:
                if fk.name in defer_set:
                    continue
                rs = fk.ref_schema or schema
                hits_added_col = any((rs, fk.ref_table, rc) in added_cols for rc in fk.ref_columns)
                hits_added_uq = (rs, fk.ref_table, fk.ref_columns) in added_uniques
                if hits_added_col or hits_added_uq:
                    newly_deferred.append(fk.name)
                    extra_fks.append(AddForeignKey(table=op.table.name, fk=fk))
            if newly_deferred:
                merged = tuple(sorted(defer_set | set(newly_deferred)))
                out.append(replace(op, defer_fks=merged))
                continue
        out.append(op)
    out.extend(extra_fks)
    return out


def _order_ops_by_dependencies(ops: list[MigrationOp], *, schema: str) -> list[MigrationOp]:
    """Deterministically topologically sort migration ops via `requires` / `provides` sets (F7)."""
    ops = _defer_cross_op_fks(ops, schema=schema)
    n = len(ops)
    providers: dict[_ResourceKey, list[int]] = defaultdict(list)
    for idx, op in enumerate(ops):
        for res in _op_provides(op, schema):
            providers[res].append(idx)

    adj: list[set[int]] = [set() for _ in range(n)]
    indeg = [0] * n
    for idx, op in enumerate(ops):
        for req in _op_requires(op, schema):
            for prov in providers.get(req, ()):
                if prov != idx and idx not in adj[prov]:
                    adj[prov].add(idx)
                    indeg[idx] += 1

    ready = [i for i in range(n) if indeg[i] == 0]
    ordered: list[MigrationOp] = []
    emitted: set[int] = set()
    while ready:
        ready.sort()
        cur_idx = ready.pop(0)
        emitted.add(cur_idx)
        ordered.append(ops[cur_idx])
        for nxt in sorted(adj[cur_idx]):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)

    # Preserve remaining ops in original order if any unexpected cycle remains
    if len(emitted) < n:  # pragma: no cover - cycles already broken by defer_fks
        ordered.extend(ops[i] for i in range(n) if i not in emitted)
    return ordered


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    ops: list[MigrationOp] = []
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if new_table_names:
        ops.extend(_diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))

    for tname in shared_table_names:
        canon_tbl = canonical_desired.tables[tname] if canonical_desired is not None else None
        ops.extend(
            _diff_existing_table(
                tname,
                current.tables[tname],
                desired.tables[tname],
                schema=schema,
                canon_des=canon_tbl,
            )
        )

    if dropped_table_names:
        drop_order, _ = _topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            ops.append(DropTable(table=tname))

    return tuple(_order_ops_by_dependencies(ops, schema=schema))


def detect_potential_renames(
    current: SchemaSnapshot, desired: SchemaSnapshot
) -> tuple[tuple[str, str, str], ...]:
    """Return `(table, old_col, new_col)` hints where a dropped & added column share PG type."""
    hints: list[tuple[str, str, str]] = []
    for tname in sorted(set(current.tables) & set(desired.tables)):
        cur_cols = current.tables[tname].column_map()
        des_cols = desired.tables[tname].column_map()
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
    """Compare last DB-recorded `SchemaSnapshot` against live `pg_catalog` introspection."""
    ops = diff_snapshots(recorded, live)
    items: list[DriftItem] = []
    for op in ops:
        if isinstance(op, ValidateConstraint):
            continue
        if isinstance(op, DropIndex) and any(
            t == op.table and idx == op.name for t, idx in live.invalid_indexes
        ):
            continue
        items.append(
            DriftItem(
                kind=op.op_kind,
                table=op_target_table(op) or "",
                detail=f"Live DB differs from last recorded snapshot ({op.op_kind})",
            )
        )
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
    )
