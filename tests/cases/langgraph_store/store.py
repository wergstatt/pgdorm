"""Drop-in LangGraph `BaseStore` on assimilated `pgdorm` tables with 1-RTT pipelined `abatch`."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.store.base import (
    BaseStore,
    GetOp,
    Item,
    ListNamespacesOp,
    Op,
    PutOp,
    Result,
    SearchItem,
    SearchOp,
)

import pgdorm as pg


class StoreEntry(pg.Table):
    """Assimilated LangGraph `store` table with unique `(prefix, key)`."""

    store_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
    prefix: pg.Col[str]
    key: pg.Col[str]
    value: pg.Col[pg.Jsonb[dict[str, Any]]]
    created_at: pg.Col[datetime]
    updated_at: pg.Col[datetime]
    expires_at: pg.Col[datetime | None] = pg.col(default=None)
    ttl_minutes: pg.Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.prefix, cls.key),)


def _ns_to_prefix(namespace: tuple[str, ...]) -> str:
    return ".".join(namespace)


def _prefix_to_ns(prefix: str) -> tuple[str, ...]:
    return tuple(prefix.split(".")) if prefix else ()


def _matches_filter(value: dict[str, Any], filt: dict[str, Any] | None) -> bool:
    if not filt:
        return True
    return all(value.get(k) == v for k, v in filt.items())


def _matches_ns_condition(ns: tuple[str, ...], op: ListNamespacesOp) -> bool:
    for cond in op.match_conditions or ():
        path = cond.path
        if cond.match_type == "prefix":
            if len(ns) < len(path):
                return False
            if any(p != "*" and ns[i] != p for i, p in enumerate(path)):
                return False
        elif cond.match_type == "suffix":
            if len(ns) < len(path):
                return False
            tail = ns[len(ns) - len(path) :]
            if any(p != "*" and tail[i] != p for i, p in enumerate(path)):
                return False
    return True


def _row_to_item(row: StoreEntry) -> Item:
    return Item(
        value=dict(row.value),
        key=row.key,
        namespace=_prefix_to_ns(row.prefix),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class PgdormStore(BaseStore):
    """Async LangGraph `BaseStore` fusing `abatch` into a single 1-RTT PostgreSQL pipeline."""

    def __init__(self, pool: pg.Pool) -> None:
        self._pool = pool
        self.calls: list[str] = []

    async def setup(self) -> None:
        await self._pool.create_all(StoreEntry)

    def batch(self, ops: Iterable[Op]) -> list[Result]:
        raise NotImplementedError("PgdormStore is async-only; use abatch/aput/aget/asearch.")

    async def abatch(self, ops: Iterable[Op]) -> list[Result]:
        """Fuse PutOps (UNNEST upsert + deletes), GetOps, SearchOps, and ListNamespaces in 1 RTT."""
        op_list = list(ops)
        if not op_list:
            return []
        self.calls.append("abatch")

        now = datetime.now(UTC)
        upsert_rows: list[StoreEntry] = []
        delete_keys: list[tuple[str, str]] = []
        for op in op_list:
            if isinstance(op, PutOp):
                prefix = _ns_to_prefix(op.namespace)
                if op.value is None:
                    delete_keys.append((prefix, op.key))
                else:
                    ttl = getattr(op, "ttl", None)
                    expires = now + timedelta(minutes=ttl) if ttl is not None else None
                    upsert_rows.append(
                        StoreEntry(
                            prefix=prefix,
                            key=op.key,
                            value=dict(op.value),
                            created_at=now,
                            updated_at=now,
                            expires_at=expires,
                            ttl_minutes=int(ttl) if ttl is not None else None,
                        )
                    )

        handles: dict[int, tuple[str, Any]] = {}
        # --- doc:abatch_pipeline ---
        async with self._pool.pipeline() as pipe:
            if upsert_rows:
                pipe.add(
                    pg.insert_many(StoreEntry, upsert_rows).on_conflict_do_update(
                        StoreEntry.prefix,
                        StoreEntry.key,
                        value=pg.excluded(StoreEntry.value),
                        updated_at=pg.excluded(StoreEntry.updated_at),
                        expires_at=pg.excluded(StoreEntry.expires_at),
                        ttl_minutes=pg.excluded(StoreEntry.ttl_minutes),
                    )
                )
            for prefix, key in delete_keys:
                pipe.add(
                    pg.delete(StoreEntry).where(
                        (StoreEntry.prefix == prefix) & (StoreEntry.key == key)
                    )
                )
            for idx, op in enumerate(op_list):
                if isinstance(op, GetOp):
                    prefix = _ns_to_prefix(op.namespace)
                    h = pipe.add(
                        pg.select(StoreEntry).where(
                            (StoreEntry.prefix == prefix) & (StoreEntry.key == op.key)
                        )
                    )
                    handles[idx] = ("get", h)
                elif isinstance(op, SearchOp):
                    prefix = _ns_to_prefix(op.namespace_prefix)
                    stmt = pg.select(StoreEntry)
                    if prefix:
                        stmt = stmt.where(
                            (StoreEntry.prefix == prefix) | StoreEntry.prefix.like(f"{prefix}.%")
                        )
                    stmt = stmt.order_by(StoreEntry.prefix.asc(), StoreEntry.key.asc())
                    handles[idx] = ("search", pipe.add(stmt))
                elif isinstance(op, ListNamespacesOp):
                    h = pipe.add(pg.select(StoreEntry).order_by(StoreEntry.prefix.asc()))
                    handles[idx] = ("list_ns", h)
        # --- /doc:abatch_pipeline ---

        return self._collect_results(op_list, handles)

    def _collect_results(
        self, op_list: list[Op], handles: dict[int, tuple[str, Any]]
    ) -> list[Result]:
        results: list[Result] = []
        for idx, op in enumerate(op_list):
            if isinstance(op, PutOp):
                results.append(None)
                continue
            kind, handle = handles[idx]
            if kind == "get":
                rows: list[StoreEntry] = handle.all()
                results.append(_row_to_item(rows[0]) if rows else None)
            elif kind == "search":
                assert isinstance(op, SearchOp)
                rows = handle.all()
                matched = [
                    SearchItem(
                        namespace=_prefix_to_ns(r.prefix),
                        key=r.key,
                        value=dict(r.value),
                        created_at=r.created_at,
                        updated_at=r.updated_at,
                        score=None,
                    )
                    for r in rows
                    if _matches_filter(dict(r.value), op.filter)
                ]
                results.append(matched[op.offset : op.offset + op.limit])
            elif kind == "list_ns":
                assert isinstance(op, ListNamespacesOp)
                prefixes: list[str] = [r.prefix for r in handle.all()]
                seen: list[tuple[str, ...]] = []
                for p in prefixes:
                    ns = _prefix_to_ns(p)
                    if not _matches_ns_condition(ns, op):
                        continue
                    if op.max_depth is not None:
                        ns = ns[: op.max_depth]
                    if ns not in seen:
                        seen.append(ns)
                results.append(seen[op.offset : op.offset + op.limit])
        return results
