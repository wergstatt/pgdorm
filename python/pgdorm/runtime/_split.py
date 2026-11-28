from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, overload

from pgdorm.query import Select, select
from pgdorm.schema import ColBase, Expr, OrderSpec, PgValue, Table


class SplitRelationProto(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def child_table(self) -> type[Table]: ...
    @property
    def child_fk(self) -> ColBase: ...
    @property
    def parent_key(self) -> ColBase: ...
    @property
    def where(self) -> Expr | None: ...
    @property
    def order_by(self) -> tuple[OrderSpec, ...]: ...
    @property
    def unfiltered_reason(self) -> str | None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class SplitRelation[ChildT: Table = Table]:
    """Child collection specification for 1-RTT pipelined `SplitQuery` loading."""

    name: str
    child_table: type[ChildT]
    child_fk: ColBase
    parent_key: ColBase
    where: Expr | None = None
    order_by: tuple[OrderSpec, ...] = ()
    unfiltered_reason: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SplitResult[ParentT: Table]:
    """Snapshot-consistent result of `pool.split_load(...)` (zero Cartesian row explosion)."""

    parents: tuple[ParentT, ...]
    children: Mapping[str, dict[PgValue, list[Table]]]

    @overload
    def for_parent[ChildT: Table](
        self, relation: SplitRelation[ChildT], parent_key_value: PgValue
    ) -> list[ChildT]: ...

    @overload
    def for_parent(
        self, relation: str, parent_key_value: PgValue
    ) -> list[Any]: ...  # typing-boundary: string-keyed heterogeneous child lookup

    def for_parent[ChildT: Table](
        self, relation: str | SplitRelation[ChildT], parent_key_value: PgValue
    ) -> list[ChildT] | list[Any]:  # typing-boundary: impl union for string-keyed fallback
        key = relation.name if isinstance(relation, SplitRelation) else relation
        return self.children[key].get(parent_key_value, [])


def _dedup_key(row: Table) -> tuple[type[Table], tuple[PgValue, ...]] | None:
    cls = type(row)
    pk_cols = [n for n in cls.__pg_column_order__ if cls.__pg_columns__[n].primary_key]
    if not pk_cols:
        return None
    return (cls, tuple(getattr(row, cls.__pg_columns__[n].slot_name) for n in pk_cols))


def build_child_queries(
    parents: Sequence[Table],
    relations: Sequence[SplitRelationProto],
) -> list[tuple[SplitRelationProto, Select[Table]]]:
    queries: list[tuple[SplitRelationProto, Select[Table]]] = []
    for rel in relations:
        key_slot = rel.parent_key.slot_name
        keys: list[PgValue] = list(dict.fromkeys(getattr(p, key_slot) for p in parents))
        q: Select[Table] = select(rel.child_table).where(rel.child_fk.in_any(keys))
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
    relations_and_rows: Sequence[tuple[SplitRelationProto, Sequence[Table]]],
    *,
    dedup: bool = True,
) -> dict[str, dict[PgValue, list[Table]]]:
    # Query-scoped identity map (EF Core `NoTrackingWithIdentityResolution` pattern):
    # deduplicates shared entity instances within this single load, then discards immediately.
    identity: dict[tuple[type[Table], tuple[PgValue, ...]], Table] = {}
    grouped: dict[str, dict[PgValue, list[Table]]] = {}
    for rel, rows in relations_and_rows:
        fk_slot = rel.child_fk.slot_name
        buckets: dict[PgValue, list[Table]] = {
            getattr(p, rel.parent_key.slot_name): [] for p in parents
        }
        for row in rows:
            instance = row
            if dedup:
                key = _dedup_key(row)
                if key is not None:
                    instance = identity.setdefault(key, row)
            fk_val: PgValue = getattr(instance, fk_slot)
            buckets.setdefault(fk_val, []).append(instance)
        grouped[rel.name] = buckets
    return grouped
