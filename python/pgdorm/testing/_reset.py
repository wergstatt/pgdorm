"""Topological table ordering and 1-RTT `reset_tables()` helper for PostgreSQL tests."""

from collections import deque
from collections.abc import Sequence

from pgdorm.testing._root import pgd
from pgdorm.typing import FrozenRegistry, Pool, Registry, Table

type _AnyTable = type[object]
type _ResetItem = _AnyTable | Registry | FrozenRegistry


def _flatten_reset_items(items: Sequence[_ResetItem]) -> tuple[_AnyTable, ...]:
    out: list[_AnyTable] = []
    seen: set[_AnyTable] = set()
    for item in items:
        tables: Sequence[_AnyTable] = (
            item.tables if isinstance(item, (Registry, FrozenRegistry)) else (item,)
        )
        for tbl in tables:
            if tbl not in seen:
                seen.add(tbl)
                out.append(tbl)
    return tuple(out)


def _physical_root(tbl: _AnyTable) -> _AnyTable:
    root = getattr(tbl, "__pg_sti_root__", None)
    return root if isinstance(root, type) and issubclass(root, Table) else tbl


def _table_schema_key(tbl: _AnyTable, default_schema: str) -> tuple[str, str]:
    schema = getattr(tbl, "__pg_schema__", None) or default_schema
    return (str(schema), str(getattr(tbl, "__pg_table__", "")))


def _is_resettable_table(tbl: _AnyTable) -> bool:
    if not (isinstance(tbl, type) and issubclass(tbl, Table)):
        return False
    if issubclass(tbl, pgd.TypeTable):
        return False
    if getattr(tbl, "__pg_abstract__", False):
        return False
    return not getattr(tbl, "__pg_read_only__", False)


def _dedup_resettable(
    tables: Sequence[_AnyTable],
    excluded_keys: set[tuple[str, str]],
    default_schema: str,
) -> dict[tuple[str, str], type[Table]]:
    by_key: dict[tuple[str, str], type[Table]] = {}
    for raw in tables:
        root = _physical_root(raw)
        if not _is_resettable_table(root):
            continue
        assert isinstance(root, type) and issubclass(root, Table)
        key = _table_schema_key(root, default_schema)
        if key in excluded_keys or key in by_key:
            continue
        by_key[key] = root
    return by_key


def _build_delete_graph(
    by_key: dict[tuple[str, str], type[Table]],
    default_schema: str,
) -> tuple[dict[tuple[str, str], list[tuple[str, str]]], dict[tuple[str, str], int]]:
    dependents: dict[tuple[str, str], list[tuple[str, str]]] = {k: [] for k in by_key}
    in_degree: dict[tuple[str, str], int] = dict.fromkeys(by_key, 0)
    for child_key, tbl in by_key.items():
        for fk in getattr(tbl, "__pg_resolved_fks__", ()):
            ref_schema = getattr(fk, "ref_schema", None) or default_schema
            parent_key = (str(ref_schema), str(fk.ref_table))
            if (
                parent_key != child_key
                and parent_key in by_key
                and parent_key not in dependents[child_key]
            ):
                dependents[child_key].append(parent_key)
                in_degree[parent_key] += 1
    return dependents, in_degree


def _order_tables_for_reset(
    tables: Sequence[_ResetItem],
    exclude: Sequence[_ResetItem],
    *,
    default_schema: str = "public",
) -> tuple[type[Table], ...]:
    flat_tables = _flatten_reset_items(tables)
    flat_exclude = _flatten_reset_items(exclude)
    excluded_keys = {_table_schema_key(_physical_root(t), default_schema) for t in flat_exclude}
    by_key = _dedup_resettable(flat_tables, excluded_keys, default_schema)
    if not by_key:
        return ()

    dependents, in_degree = _build_delete_graph(by_key, default_schema)
    queue: deque[tuple[str, str]] = deque(sorted(k for k, deg in in_degree.items() if deg == 0))
    ordered_keys: list[tuple[str, str]] = []
    while queue:
        curr = queue.popleft()
        ordered_keys.append(curr)
        for nxt in sorted(dependents[curr]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(ordered_keys) < len(by_key):
        ordered_set = set(ordered_keys)
        ordered_keys.extend(sorted(k for k in by_key if k not in ordered_set))
    return tuple(by_key[k] for k in ordered_keys)


def _nullable_self_fk_cols(tbl: type[Table], default_schema: str) -> tuple[str, ...]:
    self_key = _table_schema_key(tbl, default_schema)
    cols_map: dict[str, object] = getattr(tbl, "__pg_columns__", {})
    nullable_cols: list[str] = []
    for fk in getattr(tbl, "__pg_resolved_fks__", ()):
        ref_schema = getattr(fk, "ref_schema", None) or default_schema
        if (str(ref_schema), str(fk.ref_table)) != self_key:
            continue
        for col_name in fk.columns:
            col = cols_map.get(col_name)
            if (
                col is not None
                and getattr(col, "nullable", False)
                and col_name not in nullable_cols
            ):
                nullable_cols.append(col_name)
    return tuple(nullable_cols)


async def reset_tables(
    pool: Pool,
    *tables: _ResetItem,
    exclude: Sequence[_ResetItem] = (),
) -> list[str]:
    default_schema = getattr(pool, "search_path", None) or "public"
    ordered = _order_tables_for_reset(tables, exclude, default_schema=default_schema)
    if not ordered:
        return []

    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for tbl in ordered:
            self_cols = _nullable_self_fk_cols(tbl, default_schema)
            if self_cols:
                null_updates = dict.fromkeys(self_cols, None)
                pipe.add(
                    pgd.update(tbl)
                    .set(**null_updates)
                    .allow_full_table(reason="reset_tables clears nullable self-FKs")
                )
            pipe.add(pgd.delete(tbl).allow_full_table(reason="reset_tables clears test table"))
    return [str(tbl.__pg_table__) for tbl in ordered]


__all__ = [
    "_ResetItem",
    "_flatten_reset_items",
    "_order_tables_for_reset",
    "reset_tables",
]
