from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from graphlib import TopologicalSorter

from pgdorm.migrate._catalog import SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    expr_referenced_columns,
    split_table,
)
from pgdorm.migrate._plan._ops import (
    AddColumn,
    AddForeignKey,
    AddTemporalConstraint,
    AddUnique,
    CreateTable,
    MigrationOp,
    RenameColumn,
    RenameTable,
)
from pgdorm.migrate.enums import DependencyState

__all__ = [
    "DependencyState",
    "OperationDependency",
    "expr_referenced_columns",
    "op_provides",
    "op_requires",
    "order_ops_by_dependencies",
]


def _defer_table_fks(
    op: CreateTable,
    *,
    schema: str,
    added_cols: set[tuple[str, str, str]],
    added_uniques: set[tuple[str, str, frozenset[str]]],
) -> tuple[CreateTable, list[AddForeignKey]]:
    defer_set = set(op.defer_fks)
    newly_deferred: list[str] = []
    extra_fks: list[AddForeignKey] = []
    for fk in op.table.foreign_keys:
        if fk.name in defer_set:
            continue
        rs = fk.ref_schema or schema
        if (
            any((rs, fk.ref_table, rc) in added_cols for rc in fk.ref_columns)
            or (
                rs,
                fk.ref_table,
                frozenset(fk.ref_columns),
            )
            in added_uniques
        ):
            newly_deferred.append(fk.name)
            extra_fks.append(AddForeignKey(table=op.table.name, schema=op.table.schema, fk=fk))
    if not newly_deferred:
        return op, []
    return replace(op, defer_fks=tuple(sorted(defer_set | set(newly_deferred)))), extra_fks


def _defer_cross_op_fks(ops: list[MigrationOp], *, schema: str) -> list[MigrationOp]:
    """Defer inline FKs on new tables that target columns/UNIQUEs added to existing tables."""
    added_cols = {
        (*split_table(op._table_str(), schema), op.column.name)
        for op in ops
        if isinstance(op, AddColumn)
    }
    added_uniques = {
        *(
            (*split_table(op._table_str(), schema), frozenset(op.unique.columns))
            for op in ops
            if isinstance(op, AddUnique)
        ),
        *(
            (
                *split_table(op._table_str(), schema),
                frozenset((*op.temporal.columns, op.temporal.range_column)),
            )
            for op in ops
            if isinstance(op, AddTemporalConstraint)
        ),
    }
    if not added_cols and not added_uniques:
        return ops

    out: list[MigrationOp] = []
    extra_fks: list[AddForeignKey] = []
    for op in ops:
        if isinstance(op, CreateTable):
            updated_op, deferred = _defer_table_fks(
                op, schema=schema, added_cols=added_cols, added_uniques=added_uniques
            )
            out.append(updated_op)
            extra_fks.extend(deferred)
        else:
            out.append(op)
    out.extend(extra_fks)
    return out


def op_provides(
    op: MigrationOp, schema: str, *, current: SchemaSnapshot | None = None
) -> frozenset[OperationDependency]:
    """Return typed `OperationDependency` states produced by executing `op`."""
    return op.provides(schema, current=current)


def op_requires(
    op: MigrationOp, schema: str, *, known_cols_by_table: dict[str, set[str]]
) -> frozenset[OperationDependency]:
    """Return typed `OperationDependency` states that must hold before executing `op`."""
    return op.requires(schema, known_cols_by_table=known_cols_by_table)


def _known_columns_by_table(
    ops: Sequence[MigrationOp], current: SchemaSnapshot | None
) -> dict[str, set[str]]:
    cols: dict[str, set[str]] = defaultdict(set)
    if current is not None:
        for tname, tbl in current.tables.items():
            cnames = {c.name for c in tbl.columns}
            cols[tname].update(cnames)
            cols[tbl.name].update(cnames)
    for op in ops:
        if isinstance(op, CreateTable):
            cols[op.table.name].update(c.name for c in op.table.columns)
        elif isinstance(op, AddColumn):
            cols[op._table_str()].add(op.column.name)
        elif isinstance(op, RenameColumn):
            cols[op._table_str()].add(op.new_name)
        elif isinstance(op, RenameTable) and op.old_name in cols:
            cols[op.new_name].update(cols[op.old_name])
    return cols


def order_ops_by_dependencies(
    ops: Sequence[MigrationOp], *, schema: str, current: SchemaSnapshot | None = None
) -> list[MigrationOp]:
    """Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`)."""
    op_list = _defer_cross_op_fks(list(ops), schema=schema)
    known_cols = _known_columns_by_table(op_list, current)
    providers: dict[OperationDependency, list[int]] = defaultdict(list)
    for idx, op in enumerate(op_list):
        for dep_item in op_provides(op, schema, current=current):
            providers[dep_item].append(idx)

    ts: TopologicalSorter[int] = TopologicalSorter()
    for idx, op in enumerate(op_list):
        preds = [
            prov
            for req in op_requires(op, schema, known_cols_by_table=known_cols)
            for prov in providers.get(req, ())
            if prov != idx  # pragma: no branch - an op never provides its own prerequisite
        ]
        ts.add(idx, *preds)

    ts.prepare()
    ordered: list[MigrationOp] = []
    ready_pool: list[int] = []
    while ts.is_active():
        ready_pool.extend(ts.get_ready())
        ready_pool.sort()
        cur_idx = ready_pool.pop(0)
        ordered.append(op_list[cur_idx])
        ts.done(cur_idx)
    return ordered
