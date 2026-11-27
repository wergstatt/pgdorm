from collections import defaultdict

from pgdorm.migrate._models import (
    CheckSnapshot,
    DriftItem,
    DriftReport,
    FkSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    UniqueSnapshot,
    normalize_sql_expr,
)
from pgdorm.migrate._ops import (
    AddCheck,
    AddColumn,
    AddForeignKey,
    AddUnique,
    AlterColumnType,
    CreateIndex,
    CreateTable,
    DropColumn,
    DropColumnDefault,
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
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    """Topologically order tables by FK dependencies; defer cycle-closing FKs."""
    names = sorted(tables)
    in_set = set(names)
    deps: dict[str, set[str]] = {n: set() for n in names}
    fk_by_dep: dict[tuple[str, str], list[str]] = defaultdict(list)

    for name in names:
        for fk in tables[name].foreign_keys:
            if fk.ref_table != name and fk.ref_table in in_set:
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


def _fk_sig(fk: FkSnapshot, default_schema: str) -> tuple[object, ...]:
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


def _index_sig(idx: IndexSnapshot) -> tuple[object, ...]:
    where_norm = normalize_sql_expr(idx.where_sql)
    return (idx.columns, idx.unique, where_norm.lower() if where_norm else None)


def _pk_col_for_type_table(tbl: TableSnapshot) -> tuple[str, str] | None:
    pks = [c for c in tbl.columns if c.primary_key]
    if len(pks) == 1:  # pragma: no branch - TypeTable always has a single-column PK
        return pks[0].name, pks[0].pg_type
    return None  # pragma: no cover - TypeTable always has a single-column PK


def _diff_new_tables(new_map: dict[str, TableSnapshot]) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    create_order, deferred_map = _topo_sort_tables(new_map)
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


def _diff_table_columns(tname: str, cur: TableSnapshot, des: TableSnapshot) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_cols = cur.column_map()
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
        if old.pg_type != col.pg_type:
            ops.append(
                AlterColumnType(
                    table=tname,
                    column=col.name,
                    old_type=old.pg_type,
                    new_type=col.pg_type,
                )
            )
        if old.default_sql != col.default_sql and not col.identity and col.generated_expr is None:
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
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    cur_fk_by_sig = {_fk_sig(f, schema): f for f in cur.foreign_keys}
    des_fk_by_sig = {_fk_sig(f, schema): f for f in des.foreign_keys}
    for sig, fk in cur_fk_by_sig.items():
        if sig not in des_fk_by_sig:
            ops.append(DropConstraint(table=tname, name=fk.name))
        elif not fk.validated:
            ops.append(ValidateConstraint(table=tname, name=fk.name))
    for sig, fk in des_fk_by_sig.items():
        if sig not in cur_fk_by_sig:
            ops.append(AddForeignKey(table=tname, fk=fk))

    cur_uq_by_sig = {_unique_sig(u): u for u in cur.unique_constraints}
    des_uq_by_sig = {_unique_sig(u): u for u in des.unique_constraints}
    for sig, uq in cur_uq_by_sig.items():
        if sig not in des_uq_by_sig:
            ops.append(DropConstraint(table=tname, name=uq.name))
    for sig, uq in des_uq_by_sig.items():
        if sig not in cur_uq_by_sig:
            ops.append(AddUnique(table=tname, unique=uq))

    cur_chk_by_name = {c.name: c for c in cur.checks}
    des_chk_by_name = {c.name: c for c in des.checks}
    cur_chk_sigs = {_check_sig(c): c for c in cur.checks}
    des_chk_sigs = {_check_sig(c): c for c in des.checks}
    for chk in cur.checks:
        if chk.name not in des_chk_by_name and _check_sig(chk) not in des_chk_sigs:
            ops.append(DropConstraint(table=tname, name=chk.name))
        elif not chk.validated:
            ops.append(ValidateConstraint(table=tname, name=chk.name))
    for chk in des.checks:
        if chk.name not in cur_chk_by_name and _check_sig(chk) not in cur_chk_sigs:
            ops.append(AddCheck(table=tname, check=chk))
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
) -> list[MigrationOp]:
    ops: list[MigrationOp] = []
    is_part = des.partition_by is not None or cur.partition_by is not None
    des_cols = des.column_map()

    # Repair leftover invalid concurrent indexes before altering columns.
    cur_valid_indexes: list[IndexSnapshot] = []
    for idx in cur.indexes:
        if not idx.valid:
            ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        else:
            cur_valid_indexes.append(idx)

    ops.extend(_diff_table_columns(tname, cur, des))
    ops.extend(_diff_table_constraints(tname, cur, des, schema=schema))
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


def diff_snapshots(current: SchemaSnapshot, desired: SchemaSnapshot) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    ops: list[MigrationOp] = []
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if new_table_names:
        ops.extend(_diff_new_tables({n: desired.tables[n] for n in new_table_names}))

    for tname in shared_table_names:
        ops.extend(
            _diff_existing_table(tname, current.tables[tname], desired.tables[tname], schema=schema)
        )

    if dropped_table_names:
        drop_order, _ = _topo_sort_tables({n: current.tables[n] for n in dropped_table_names})
        for tname in reversed(drop_order):
            ops.append(DropTable(table=tname))

    return tuple(ops)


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
