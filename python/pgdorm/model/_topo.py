import heapq
from collections.abc import Sequence

from pgdorm.model._constraints import CtiSubtypeInfo, StiVariantInfo
from pgdorm.model._table import AnyTable
from pgdorm.model._types import SchemaLintError, TableRef


def _table_key(tbl: TableRef, default_schema: str | None) -> tuple[str | None, str]:
    return (tbl.__pg_schema__ or default_schema, tbl.__pg_table__)


def _deduplicate_physical_tables(
    tables: Sequence[AnyTable],
    default_schema: str | None,
) -> tuple[list[AnyTable], dict[tuple[str | None, str], int]]:
    unique: list[AnyTable] = []
    index_by_key: dict[tuple[str | None, str], int] = {}
    for raw_tbl in tables:
        if raw_tbl.__pg_abstract__:
            raise TypeError(f"Cannot create database table for abstract mixin {raw_tbl.__name__!r}")
        tbl: AnyTable = (
            raw_tbl.__pg_inheritance__.root
            if isinstance(raw_tbl.__pg_inheritance__, StiVariantInfo)
            else raw_tbl
        )
        key = _table_key(tbl, default_schema)
        if key not in index_by_key:
            index_by_key[key] = len(unique)
            unique.append(tbl)
    return unique, index_by_key


def _table_dep_indices(
    tbl: AnyTable,
    idx: int,
    index_by_key: dict[tuple[str | None, str], int],
    default_schema: str | None,
) -> set[int]:
    deps: set[int] = set()
    for fk in tbl.__pg_resolved_fks__:
        ref_idx = index_by_key.get((fk.ref_schema or default_schema, fk.ref_table))
        if ref_idx is not None and ref_idx != idx:
            deps.add(ref_idx)
    inh = tbl.__pg_inheritance__
    if isinstance(inh, CtiSubtypeInfo):
        parent_idx = index_by_key.get(_table_key(inh.parent, default_schema))
        if parent_idx is not None and parent_idx != idx:  # pragma: no branch
            deps.add(parent_idx)
    return deps


def _collect_dependency_graph(
    unique: Sequence[AnyTable],
    index_by_key: dict[tuple[str | None, str], int],
    default_schema: str | None,
) -> tuple[list[list[int]], list[int]]:
    n = len(unique)
    dependents: list[list[int]] = [[] for _ in range(n)]
    in_degree = [0] * n
    for idx, tbl in enumerate(unique):
        for dep in _table_dep_indices(tbl, idx, index_by_key, default_schema):
            dependents[dep].append(idx)
            in_degree[idx] += 1
    return dependents, in_degree


def order_tables_for_ddl(
    tables: Sequence[AnyTable],
    *,
    default_schema: str | None = None,
) -> tuple[AnyTable, ...]:
    """Deduplicate STI variants and return physical tables in FK/CTI topological order."""
    unique, index_by_key = _deduplicate_physical_tables(tables, default_schema)
    dependents, in_degree = _collect_dependency_graph(unique, index_by_key, default_schema)
    ready = [i for i, deg in enumerate(in_degree) if deg == 0]
    heapq.heapify(ready)
    ordered_idx: list[int] = []
    while ready:
        cur = heapq.heappop(ready)
        ordered_idx.append(cur)
        for nxt in dependents[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(ready, nxt)
    if len(ordered_idx) != len(unique):
        ordered_set = set(ordered_idx)
        cyclic = sorted(unique[i].__name__ for i in range(len(unique)) if i not in ordered_set)
        raise SchemaLintError(
            "Circular foreign-key dependency detected among tables: "
            f"{', '.join(cyclic)}; break the cycle before calling create_all/drop_all."
        )
    return tuple(unique[i] for i in ordered_idx)
