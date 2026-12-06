from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter
from typing import Protocol, cast

from pgdorm.model import ColBase, Expr, OrderSpec, PgValue, Table
from pgdorm.query import Select, select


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
    def where(self) -> Expr[bool] | None: ...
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
    where: Expr[bool] | None = None
    order_by: tuple[OrderSpec, ...] = ()
    unfiltered_reason: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SplitResult[ParentT: Table]:
    """Snapshot-consistent result of `pool.split_load(...)` (zero Cartesian row explosion)."""

    parents: tuple[ParentT, ...]
    children: Mapping[str, dict[PgValue, list[Table]]]

    def for_parent[ChildT: Table](
        self, relation: SplitRelation[ChildT], parent_key_value: PgValue
    ) -> list[ChildT]:
        # typing-boundary: heterogeneous children dict keyed by typed SplitRelation[ChildT].name
        return cast(list[ChildT], self.children[relation.name].get(parent_key_value, []))


def build_child_queries(
    parents: Sequence[Table],
    relations: Sequence[SplitRelationProto],
) -> list[tuple[SplitRelationProto, Select[Table]]]:
    queries: list[tuple[SplitRelationProto, Select[Table]]] = []
    for rel in relations:
        key_slot = rel.parent_key.slot_name
        keys: list[PgValue] = list(dict.fromkeys(getattr(p, key_slot) for p in parents))
        q: Select[Table] = select(rel.child_table).where(rel.child_fk._in_any_raw(keys))
        if rel.unfiltered_reason is not None:
            q = q.unfiltered(reason=rel.unfiltered_reason)
        if rel.where is not None:
            q = q.where(rel.where)
        if rel.order_by:
            q = q.order_by(*rel.order_by)
        queries.append((rel, q))
    return queries


def _pk_slots_for(cls: type[Table]) -> tuple[str, ...]:
    return tuple(
        cls.__pg_columns__[n].slot_name
        for n in cls.__pg_column_order__
        if cls.__pg_columns__[n].primary_key
    )


def _group_relation_rows(
    parents: Sequence[Table],
    rel: SplitRelationProto,
    rows: Sequence[Table],
    identity: dict[tuple[type[Table], object], Table],
    *,
    dedup: bool,
) -> dict[PgValue, list[Table]]:
    get_fk = attrgetter(rel.child_fk.slot_name)
    get_parent_key = attrgetter(rel.parent_key.slot_name)
    buckets: dict[PgValue, list[Table]] = {get_parent_key(p): [] for p in parents}
    # perf: hoist PK slot lookup and attrgetter once per relation to avoid per-row
    # column-order scans and tuple allocations in split_load hot loops
    pk_slots = _pk_slots_for(rel.child_table) if dedup else ()
    if pk_slots:
        get_pk = attrgetter(*pk_slots)
        for row in rows:
            instance = identity.setdefault((type(row), get_pk(row)), row)
            buckets.setdefault(get_fk(instance), []).append(instance)
        return buckets
    for row in rows:
        buckets.setdefault(get_fk(row), []).append(row)
    return buckets


def group_split_children(
    parents: Sequence[Table],
    relations_and_rows: Sequence[tuple[SplitRelationProto, Sequence[Table]]],
    *,
    dedup: bool = True,
) -> dict[str, dict[PgValue, list[Table]]]:
    # Query-scoped identity map (EF Core `NoTrackingWithIdentityResolution` pattern):
    # deduplicates shared entity instances within this single load, then discards immediately.
    identity: dict[tuple[type[Table], object], Table] = {}
    return {
        rel.name: _group_relation_rows(parents, rel, rows, identity, dedup=dedup)
        for rel, rows in relations_and_rows
    }
