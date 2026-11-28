from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pgdorm.query import Select, select
from pgdorm.schema import Col, Expr, OrderSpec, Table


@dataclass(frozen=True, kw_only=True, slots=True)
class SplitRelation:
    """Child collection specification for 1-RTT pipelined `SplitQuery` loading."""

    name: str
    child_table: type[Table]
    child_fk: Col[Any]
    parent_key: Col[Any]
    where: Expr | None = None
    order_by: tuple[OrderSpec, ...] = ()
    unfiltered_reason: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SplitResult[ParentT: Table]:
    """Snapshot-consistent result of `pool.split_load(...)` (zero Cartesian row explosion)."""

    parents: tuple[ParentT, ...]
    children: Mapping[str, dict[Any, list[Any]]]

    def for_parent(self, relation: str, parent_key_value: Any) -> list[Any]:
        return self.children[relation].get(parent_key_value, [])


def _dedup_key(row: Table) -> tuple[type[Table], tuple[Any, ...]] | None:
    cls = type(row)
    pk_cols = [n for n in cls.__pg_column_order__ if cls.__pg_columns__[n].primary_key]
    if not pk_cols:
        return None
    return (cls, tuple(getattr(row, cls.__pg_columns__[n].slot_name) for n in pk_cols))


def build_child_queries(
    parents: Sequence[Table],
    relations: Sequence[SplitRelation],
) -> list[tuple[SplitRelation, Select[Any]]]:
    queries: list[tuple[SplitRelation, Select[Any]]] = []
    for rel in relations:
        key_slot = rel.parent_key.slot_name
        keys = list(dict.fromkeys(getattr(p, key_slot) for p in parents))
        q: Select[Any] = select(rel.child_table).where(rel.child_fk.in_any(keys))
        if rel.unfiltered_reason is not None:
            q = q.unfiltered(reason=rel.unfiltered_reason)
        if rel.where is not None:
            q = q.where(rel.where)
        if rel.order_by:
            q = q.order_by(*rel.order_by)
        queries.append((rel, q))
    return queries


def group_split_children(
    parents: Sequence[Table],
    relations_and_rows: Sequence[tuple[SplitRelation, Sequence[Table]]],
    *,
    dedup: bool = True,
) -> dict[str, dict[Any, list[Any]]]:
    # Query-scoped identity map (EF Core `NoTrackingWithIdentityResolution` pattern):
    # deduplicates shared entity instances within this single load, then discards immediately.
    identity: dict[tuple[type[Table], tuple[Any, ...]], Table] = {}
    grouped: dict[str, dict[Any, list[Any]]] = {}
    for rel, rows in relations_and_rows:
        fk_slot = rel.child_fk.slot_name
        buckets: dict[Any, list[Any]] = {getattr(p, rel.parent_key.slot_name): [] for p in parents}
        for row in rows:
            instance = row
            if dedup:
                key = _dedup_key(row)
                if key is not None:
                    instance = identity.setdefault(key, row)
            fk_val = getattr(instance, fk_slot)
            buckets.setdefault(fk_val, []).append(instance)
        grouped[rel.name] = buckets
    return grouped
