"""Topological dependency ordering and cyclic FK deferral for `MigrationOp` sequences."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import SchemaSnapshot
from pgdorm.migrate._plan._op_base import OperationDependency, PlanOp, dep, resolve_op_target
from pgdorm.migrate._plan._ops_columns import AddColumn, RenameColumn
from pgdorm.migrate._plan._ops_constraints import AddForeignKey, AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex
from pgdorm.migrate._plan._ops_rbac import UnmanageRole
from pgdorm.migrate._plan._ops_table import CreateTable
from pgdorm.migrate.enums import ConstraintKind, DependencyState


def _record_op_known_cols(op: PlanOp, default_schema: str, known: dict[str, set[str]]) -> None:
    if isinstance(op, CreateTable):
        sch = op.table.schema or default_schema
        known.setdefault(f"{sch}.{op.table.name}", set()).update(c.name for c in op.table.columns)
        return
    if isinstance(op, AddColumn):
        sch, bare = op.table.split(".", 1) if "." in op.table else (default_schema, op.table)
        known.setdefault(f"{sch}.{bare}", set()).add(op.column.name)
    elif isinstance(op, RenameColumn):
        sch, bare = (
            op.table.split(".", 1)
            if "." in op.table
            else (op.schema if op.schema is not None else default_schema, op.table)
        )
        known.setdefault(f"{sch}.{bare}", set()).add(op.new_name)


def _build_known_cols(
    ops: Sequence[PlanOp],
    default_schema: str,
    current: SchemaSnapshot | None,
) -> dict[str, set[str]]:
    known: dict[str, set[str]] = {}
    if current is not None:
        for tbl in current.tables.values():
            sch = tbl.schema or current.schema or default_schema
            known.setdefault(f"{sch}.{tbl.name}", set()).update(c.name for c in tbl.columns)
    for op in ops:
        _record_op_known_cols(op, default_schema, known)
    return known


def _split_deferred_fks(
    op: CreateTable,
    default_schema: str,
    deferred_targets: set[OperationDependency],
    cycle_edges: set[tuple[tuple[str, str], tuple[str, str]]],
) -> tuple[CreateTable, list[AddForeignKey]]:
    sch = op.table.schema or default_schema
    tkey = (sch, op.table.name)
    defer_names = list(op.defer_fks)
    extra_fks: list[AddForeignKey] = []
    for fk in op.table.foreign_keys:
        if fk.name in defer_names:
            continue
        ref_sch = fk.ref_schema or default_schema
        ref_key = (ref_sch, fk.ref_table)
        target_dep = dep("unique", ref_sch, fk.ref_table, ",".join(fk.ref_columns))
        if target_dep in deferred_targets or (tkey, ref_key) in cycle_edges:
            defer_names.append(fk.name)
            extra_fks.append(AddForeignKey(table=op.table.name, schema=sch, fk=fk))
    updated = replace(op, defer_fks=tuple(sorted(defer_names))) if extra_fks else op
    return updated, extra_fks


def _defer_cross_op_fks(ops: Sequence[PlanOp], default_schema: str) -> list[PlanOp]:
    """Defer inline FKs on `CreateTable` when they target an op-added temporal/unique or cycle."""
    deferred_targets: set[OperationDependency] = set()
    create_nodes: dict[tuple[str, str], CreateTable] = {}
    for op in ops:
        if op.op_kind in ("add_temporal_constraint", "add_unique", "add_primary_key"):
            deferred_targets.update(op.provides(default_schema))
        if isinstance(op, CreateTable):
            create_nodes[(op.table.schema or default_schema, op.table.name)] = op

    cycle_edges = _find_create_table_cycle_edges(create_nodes, default_schema)

    out: list[PlanOp] = []
    extra_fks: list[AddForeignKey] = []
    for op in ops:
        if isinstance(op, CreateTable):
            updated, deferred = _split_deferred_fks(
                op, default_schema, deferred_targets, cycle_edges
            )
            out.append(updated)
            extra_fks.extend(deferred)
        else:
            out.append(op)
    out.extend(extra_fks)
    return out


def _build_create_table_adj(
    create_nodes: dict[tuple[str, str], CreateTable],
    default_schema: str,
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    adj: dict[tuple[str, str], list[tuple[str, str]]] = {k: [] for k in create_nodes}
    for tkey, op in create_nodes.items():
        for fk in op.table.foreign_keys:
            if fk.name in op.defer_fks:
                continue
            ref_key = (fk.ref_schema or default_schema, fk.ref_table)
            if ref_key != tkey and ref_key in create_nodes:
                adj[tkey].append(ref_key)
    return adj


def _cycle_break_edge(
    stack: list[tuple[str, str]], target: tuple[str, str]
) -> tuple[tuple[str, str], tuple[str, str]]:
    cyc = stack[stack.index(target) :]
    min_i = min(range(len(cyc)), key=lambda i: cyc[i])
    return cyc[min_i], cyc[(min_i + 1) % len(cyc)]


def _find_create_table_cycle_edges(
    create_nodes: dict[tuple[str, str], CreateTable],
    default_schema: str,
) -> set[tuple[tuple[str, str], tuple[str, str]]]:
    adj = _build_create_table_adj(create_nodes, default_schema)
    cycle_edges: set[tuple[tuple[str, str], tuple[str, str]]] = set()
    state: dict[tuple[str, str], int] = {}
    stack: list[tuple[str, str]] = []

    def _dfs(u: tuple[str, str]) -> None:
        state[u] = 1
        stack.append(u)
        for v in adj.get(u, ()):
            v_state = state.get(v, 0)
            if v_state == 1:
                cycle_edges.add(_cycle_break_edge(stack, v))
            elif v_state == 0:
                _dfs(v)
        stack.pop()
        state[u] = 2

    for node in sorted(create_nodes):
        if state.get(node, 0) == 0:
            _dfs(node)
    return cycle_edges


def _add_dep_edges(
    idx: int,
    prov_indices: Sequence[int],
    seen_edges: set[tuple[int, int]],
    adj: list[list[int]],
    in_deg: list[int],
) -> None:
    for prov_idx in prov_indices:
        if prov_idx != idx and (prov_idx, idx) not in seen_edges:
            seen_edges.add((prov_idx, idx))
            adj[prov_idx].append(idx)
            in_deg[idx] += 1


def _can_reach(adj: list[list[int]], src: int, dst: int) -> bool:
    stack = [src]
    visited = {src}
    while stack:
        cur = stack.pop()
        if cur == dst:
            return True
        for nxt in adj[cur]:
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return False


def _op_index_or_unique_name(op: PlanOp) -> str | None:
    if isinstance(op, CreateIndex):
        return op.index.name
    if isinstance(op, AddUnique):
        return op.unique.name
    if isinstance(op, DropIndex):
        return op.name
    if isinstance(op, DropConstraint) and op.constraint_kind is ConstraintKind.UNIQUE:
        return op.name
    return None


def _group_idx_uq_ops(
    ops: Sequence[PlanOp], default_schema: str
) -> tuple[
    dict[tuple[str, str], list[tuple[int, str]]], dict[tuple[str, str], list[tuple[int, str]]]
]:
    builds_by_tbl: dict[tuple[str, str], list[tuple[int, str]]] = {}
    drops_by_tbl: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for idx, op in enumerate(ops):
        obj_name = _op_index_or_unique_name(op)
        if obj_name is None:
            continue
        if isinstance(op, (CreateIndex, AddUnique)):
            tkey = resolve_op_target(op.table, default_schema)
            builds_by_tbl.setdefault(tkey, []).append((idx, obj_name))
        else:
            assert isinstance(op, (DropIndex, DropConstraint))
            explicit = op.schema if isinstance(op, DropConstraint) else None
            tkey = resolve_op_target(op.table, default_schema, explicit_schema=explicit)
            drops_by_tbl.setdefault(tkey, []).append((idx, obj_name))
    return builds_by_tbl, drops_by_tbl


def _wire_table_build_before_drop(
    b_entries: list[tuple[int, str]],
    d_entries: list[tuple[int, str]],
    seen_edges: set[tuple[int, int]],
    adj: list[list[int]],
    in_deg: list[int],
) -> None:
    built_names = {name for _, name in b_entries}
    for d_idx, d_name in d_entries:
        if d_name in built_names:
            continue
        for b_idx, _ in b_entries:
            if not _can_reach(adj, d_idx, b_idx):
                _add_dep_edges(d_idx, (b_idx,), seen_edges, adj, in_deg)


def _add_build_before_drop_edges(
    ops: Sequence[PlanOp],
    default_schema: str,
    seen_edges: set[tuple[int, int]],
    adj: list[list[int]],
    in_deg: list[int],
) -> None:
    """Order replacement `CreateIndex`/`AddUnique` before `DropIndex`/`DropConstraint(UNIQUE)`."""
    builds_by_tbl, drops_by_tbl = _group_idx_uq_ops(ops, default_schema)
    for tkey, b_entries in builds_by_tbl.items():
        if d_entries := drops_by_tbl.get(tkey):
            _wire_table_build_before_drop(b_entries, d_entries, seen_edges, adj, in_deg)


def _build_dependency_edges(
    ops: Sequence[PlanOp],
    default_schema: str,
    current: SchemaSnapshot | None,
) -> tuple[list[int], list[list[int]]]:
    n = len(ops)
    known_cols = _build_known_cols(ops, default_schema, current)
    providers: dict[OperationDependency, list[int]] = {}
    for idx, op in enumerate(ops):
        for p_dep in op.provides(default_schema, current=current):
            providers.setdefault(p_dep, []).append(idx)

    in_deg = [0] * n
    adj: list[list[int]] = [[] for _ in range(n)]
    seen_edges: set[tuple[int, int]] = set()
    for idx, op in enumerate(ops):
        for r_dep in op.requires(default_schema, known_cols_by_table=known_cols):
            _add_dep_edges(idx, providers.get(r_dep, ()), seen_edges, adj, in_deg)
        # Enforce ABSENT -> PRESENT on identical object keys (e.g. DropPolicy before CreatePolicy)
        for p_dep in op.provides(default_schema, current=current):
            if p_dep.state is DependencyState.PRESENT:
                absent_key = replace(p_dep, state=DependencyState.ABSENT)
                _add_dep_edges(idx, providers.get(absent_key, ()), seen_edges, adj, in_deg)
        if isinstance(op, UnmanageRole):
            # Stop managing a role strictly after revoking all its grants/memberships.
            revokers = [
                p_idx
                for p_dep, p_idxs in providers.items()
                if p_dep.state is DependencyState.ABSENT
                and p_dep.kind
                in (
                    "role_grant",
                    "schema_grant",
                    "table_grant",
                    "schema_sequences_grant",
                    "default_tables",
                    "default_sequences",
                )
                and op.name in (p_dep.name, p_dep.table)
                for p_idx in p_idxs
            ]
            _add_dep_edges(idx, revokers, seen_edges, adj, in_deg)
    _add_build_before_drop_edges(ops, default_schema, seen_edges, adj, in_deg)
    return in_deg, adj


def order_ops_by_dependencies(
    ops: Sequence[PlanOp],
    schema: str = "public",
    *,
    current: SchemaSnapshot | None = None,
) -> list[PlanOp]:
    """Return `ops` stably sorted to satisfy all inter-operation dependencies."""
    expanded = _defer_cross_op_fks(ops, schema)
    n = len(expanded)
    if n <= 1:
        return list(expanded)

    in_deg, adj = _build_dependency_edges(expanded, schema, current)
    ready: list[int] = [i for i in range(n) if in_deg[i] == 0]
    order: list[int] = []
    placed = [False] * n

    while len(order) < n:
        if not ready:
            next_idx = next(i for i in range(n) if not placed[i])
        else:
            ready.sort()
            next_idx = ready.pop(0)
        placed[next_idx] = True
        order.append(next_idx)
        for nxt in adj[next_idx]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0 and not placed[nxt]:
                ready.append(nxt)
    return [expanded[i] for i in order]
