from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter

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


def _collect_table_fk_edges(
    op: CreateTable,
    *,
    idx: int,
    schema: str,
    by_rel: dict[tuple[str, str], int],
) -> list[tuple[int, str]]:
    src_schema = op.table.schema or schema
    defer_set = set(op.defer_fks)
    edges: list[tuple[int, str]] = []
    for fk in op.table.foreign_keys:
        ref_idx = by_rel.get((fk.ref_schema or src_schema, fk.ref_table))
        if fk.name not in defer_set and ref_idx is not None and ref_idx != idx:
            edges.append((ref_idx, fk.name))
    return edges


def _build_create_table_fk_index(
    op_list: Sequence[MigrationOp], *, schema: str
) -> tuple[dict[tuple[str, str], int], dict[int, list[tuple[int, str]]]]:
    by_rel = {
        (op.table.schema or schema, op.table.name): idx
        for idx, op in enumerate(op_list)
        if isinstance(op, CreateTable)
    }
    fk_edges: dict[int, list[tuple[int, str]]] = {}
    for idx, op in enumerate(op_list):
        if isinstance(op, CreateTable) and (
            edges := _collect_table_fk_edges(op, idx=idx, schema=schema, by_rel=by_rel)
        ):
            fk_edges[idx] = edges
    return by_rel, fk_edges


def _find_deferred_cycle_fks(
    deps: dict[int, set[int]],
    fk_edges: dict[int, list[tuple[int, str]]],
    rel_key_by_idx: dict[int, tuple[str, str]],
) -> dict[int, set[str]]:
    deferred_by_idx: dict[int, set[str]] = defaultdict(set)
    while True:
        sorter: TopologicalSorter[int] = TopologicalSorter(
            {idx: sorted(targets) for idx, targets in sorted(deps.items())}
        )
        try:
            sorter.prepare()
        except CycleError as exc:
            path: list[int] = list(exc.args[1])
            cycle = set(path[path.index(path[-1]) : -1])
            pick = min(cycle, key=lambda i: rel_key_by_idx[i])
            cycle_targets = deps[pick] & cycle
            deferred_by_idx[pick].update(
                fk_name for target_idx, fk_name in fk_edges[pick] if target_idx in cycle_targets
            )
            deps[pick] -= cycle_targets
        else:
            return deferred_by_idx


def _apply_deferred_fks(
    op_list: Sequence[MigrationOp], deferred_by_idx: dict[int, set[str]]
) -> list[MigrationOp]:
    out: list[MigrationOp] = []
    extra_fks: list[AddForeignKey] = []
    for idx, op in enumerate(op_list):
        newly_deferred = deferred_by_idx.get(idx)
        if not (isinstance(op, CreateTable) and newly_deferred):
            out.append(op)
            continue
        merged = tuple(sorted(set(op.defer_fks) | newly_deferred))
        out.append(replace(op, defer_fks=merged))
        extra_fks.extend(
            AddForeignKey(table=op.table.name, schema=op.table.schema, fk=fk)
            for fk in op.table.foreign_keys
            if fk.name in newly_deferred
        )
    out.extend(extra_fks)
    return out


def _break_create_table_cycles(op_list: list[MigrationOp], *, schema: str) -> list[MigrationOp]:
    """Defer cycle-closing inline FKs across `CreateTable` ops so topological ordering succeeds."""
    by_rel, fk_edges = _build_create_table_fk_index(op_list, schema=schema)
    if not fk_edges:
        return op_list
    rel_key_by_idx = {idx: rel for rel, idx in by_rel.items()}
    deps: dict[int, set[int]] = {
        idx: {target for target, _ in edges} for idx, edges in fk_edges.items()
    }
    deferred_by_idx = _find_deferred_cycle_fks(deps, fk_edges, rel_key_by_idx)
    return _apply_deferred_fks(op_list, deferred_by_idx) if deferred_by_idx else op_list


def order_ops_by_dependencies(
    ops: Sequence[MigrationOp], *, schema: str, current: SchemaSnapshot | None = None
) -> list[MigrationOp]:
    """Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`)."""
    op_list = _break_create_table_cycles(
        _defer_cross_op_fks(list(ops), schema=schema), schema=schema
    )
    known_cols = _known_columns_by_table(op_list, current)
    providers: dict[OperationDependency, list[int]] = defaultdict(list)
    for idx, op in enumerate(op_list):
        for dep_item in op.provides(schema, current=current):
            providers[dep_item].append(idx)

    ts: TopologicalSorter[int] = TopologicalSorter()
    for idx, op in enumerate(op_list):
        preds = [
            prov
            for req in op.requires(schema, known_cols_by_table=known_cols)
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
