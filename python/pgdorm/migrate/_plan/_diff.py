from dataclasses import replace

from pgdorm.migrate._catalog import (
    DriftItem,
    DriftReport,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._diff_columns import diff_table_columns
from pgdorm.migrate._plan._diff_constraints import diff_table_constraints
from pgdorm.migrate._plan._diff_objects import (
    diff_new_tables,
    diff_table_comments,
    diff_table_indexes,
    diff_table_seeds,
    topo_sort_tables,
)
from pgdorm.migrate._plan._diff_programmable import diff_programmable_objects
from pgdorm.migrate._plan._diff_renames import (
    detect_potential_renames as detect_potential_renames,
)
from pgdorm.migrate._plan._ops import (
    CreateSchema,
    CreateTable,
    DropColumn,
    DropIndex,
    DropTable,
    MigrationOp,
    SetComment,
    SetTablePersistence,
    ValidateConstraint,
    op_target_table,
)
from pgdorm.migrate._plan._ops_extension import extension_ops
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate.enums import CommentPolicy


def _diff_existing_table(
    tname: str,
    cur: TableSnapshot,
    des: TableSnapshot,
    *,
    schema: str,
    canon_des: TableSnapshot | None = None,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> list[MigrationOp]:
    if cur.partition_by != des.partition_by:
        return [DropTable(table=tname), CreateTable(table=des)]
    ops: list[MigrationOp] = []
    if cur.unlogged != des.unlogged:
        ops.append(SetTablePersistence(table=tname, unlogged=des.unlogged))
    is_part = des.partition_by is not None
    des_cols = des.column_map()

    # Repair leftover invalid concurrent indexes before altering columns.
    cur_valid_indexes: list[IndexSnapshot] = []
    for idx in cur.indexes:
        if not idx.valid:
            ops.append(DropIndex(table=tname, name=idx.name, partitioned=is_part))
        else:
            cur_valid_indexes.append(idx)

    ops.extend(diff_table_columns(tname, cur, des, schema=schema, canon_des=canon_des))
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
        )
    )
    for col in cur.columns:
        if col.name not in des_cols:
            ops.append(DropColumn(table=tname, column=col.name))
    ops.extend(diff_table_seeds(tname, cur, des))
    ops.extend(diff_table_comments(tname, cur, des, comment_policy=comment_policy))
    return ops


def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> tuple[MigrationOp, ...]:
    """Compute ordered declarative `MigrationOp`s transforming `current` into `desired`."""
    ops: list[MigrationOp] = [
        CreateSchema(schema=sch, if_not_exists=True)
        for sch in sorted(desired.schemas)
        if sch != "public" and sch not in current.schemas
    ]
    ops.extend(extension_ops(current, desired))
    schema = desired.schema

    new_table_names = sorted(set(desired.tables) - set(current.tables))
    dropped_table_names = sorted(set(current.tables) - set(desired.tables))
    shared_table_names = sorted(set(desired.tables) & set(current.tables))

    if desired.schema_comment != current.schema_comment and (
        desired.schema_comment is not None or comment_policy is CommentPolicy.MANAGE
    ):
        ops.append(SetComment(kind="schema", comment=desired.schema_comment))

    if new_table_names:
        ops.extend(diff_new_tables({n: desired.tables[n] for n in new_table_names}, schema=schema))
        for n in new_table_names:
            ops.extend(
                diff_table_comments(n, None, desired.tables[n], comment_policy=comment_policy)
            )

    for tname in shared_table_names:
        canon_tbl = canonical_desired.tables[tname] if canonical_desired is not None else None
        cur, des = current.tables[tname], desired.tables[tname]
        ops.extend(
            _diff_existing_table(
                des.name,
                cur,
                des,
                schema=des.schema or schema,
                canon_des=canon_tbl,
                comment_policy=comment_policy,
            )
        )

    if dropped_table_names:
        drop_order, _ = topo_sort_tables(
            {n: current.tables[n] for n in dropped_table_names}, schema=schema
        )
        for tname in reversed(drop_order):
            dtbl = current.tables[tname]
            ops.append(DropTable(table=dtbl.name, schema=dtbl.schema))

    ops.extend(diff_programmable_objects(current, desired))
    return tuple(order_ops_by_dependencies(ops, schema=schema, current=current))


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
