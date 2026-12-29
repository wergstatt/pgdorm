"""Keyset-batched online backfill helper (`backfill_batches`) with 55P03 retry and lease fencing."""

import asyncio
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from pgdorm.migrate._catalog import MigrationError, MigrationLockError, pooler_search_path
from pgdorm.migrate._exec._ledger import MigrationLease
from pgdorm.model import BoolPredicate, ColBase, Table, TableInfo, lit
from pgdorm.query import cte, exists, select, update, with_
from pgdorm.runtime import Pool, TxOptions, sqlstate_of

ACTIVE_MIGRATION_LEASE: ContextVar[MigrationLease | None] = ContextVar(
    "pgdorm_active_migration_lease", default=None
)
_BACKFILL_RETRIES = 5
_BACKFILL_RETRY_DELAY_S = 0.05


@dataclass(frozen=True, kw_only=True, slots=True)
class _BatchSpec:
    table: type[Table]
    pk_col: ColBase[object]
    where: BoolPredicate | None
    resolved_values: dict[str, object]
    batch_size: int
    lock_timeout: str


def _pk_greater(a: object, b: object) -> bool:
    if isinstance(a, int) and isinstance(b, int):
        return a > b
    if isinstance(a, str) and isinstance(b, str):
        return a > b
    if isinstance(a, UUID) and isinstance(b, UUID):
        return a > b
    if isinstance(a, date) and isinstance(b, date):
        return a > b
    raise TypeError(
        f"Unsupported primary key cursor type for backfill_batches(): {type(a).__name__}"
    )


def _max_pk(values: Sequence[object]) -> object:
    """Return the maximum primary-key cursor value from a non-empty batch."""
    best = values[0]
    for item in values[1:]:
        if _pk_greater(item, best):
            best = item
    return best


def _resolve_backfill_targets(
    table: type[Table], values: Mapping[object, object]
) -> tuple[ColBase[object], dict[str, object]]:
    if not values:
        raise MigrationError("backfill_batches requires a non-empty `values` mapping")
    meta = TableInfo.try_of(table)
    pk_order = meta.pk_order if meta is not None else ()
    if len(pk_order) != 1:
        raise MigrationError(
            f"backfill_batches requires a single-column primary key on {table.__name__}"
        )
    assert meta is not None
    pg_cols = meta.columns
    pk_col = pg_cols[pk_order[0]]
    resolved: dict[str, object] = {}
    for key, val in values.items():
        cname = key.name if isinstance(key, ColBase) else key
        if not isinstance(cname, str) or cname not in pg_cols:
            raise MigrationError(f"Unknown column {key!r} on table {table.__name__}")
        resolved[cname] = val
    return pk_col, resolved


async def _run_single_batch(
    pool: Pool,
    spec: _BatchSpec,
    cursor: object | None,
) -> tuple[object | None, int]:
    pk_col = spec.pk_col
    pk_name = pk_col.name
    pred: BoolPredicate | None = spec.where
    if cursor is not None:
        gt_pred = pk_col > cursor
        pred = gt_pred if pred is None else (gt_pred & pred)
    active_lease = ACTIVE_MIGRATION_LEASE.get()
    lease_ok = cte("lease_ok", active_lease.renew_stmt()) if active_lease is not None else None
    if lease_ok is not None:
        lease_guard = exists(select(lease_ok).columns(lit(1)))
        pred = lease_guard if pred is None else (pred & lease_guard)
    batch = cte(
        "batch",
        select(spec.table)
        .columns(pk_col)
        .where(pred)
        .order_by(pk_col)
        .limit(spec.batch_size)
        .for_update(),
    )
    upd = (
        update(spec.table)
        .from_(batch)
        .set(**spec.resolved_values)
        .where(pk_col == batch.col(pk_name))
        .returning(pk_col)
    )
    local_settings = {"lock_timeout": spec.lock_timeout, **pooler_search_path(pool)}
    if lease_ok is not None:
        assert active_lease is not None
        updated = cte("updated", upd)
        fenced_stmt = with_(
            lease_ok,
            batch,
            updated,
            query=select(lease_ok)
            .left_join(updated, on=lit(True))
            .columns(lease_ok.col("migration_record_id"), updated.col(pk_name)),
        ).allow_unprobeable(reason="atomic lease-fenced backfill batch uses writable CTE")
        async with (
            pool.transaction(TxOptions(local_settings=local_settings)) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h_fenced = pipe.add(fenced_stmt)
        raw_rows = h_fenced.all()
        if not raw_rows:
            raise MigrationLockError(
                f"Migration lease for record {active_lease.rec_id} was lost during backfill"
            )
        pks = [row[1] for row in raw_rows if row[1] is not None]
        return (_max_pk(pks), len(pks)) if pks else (None, 0)
    async with (
        pool.transaction(TxOptions(local_settings=local_settings)) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_upd = pipe.add(upd)
    rows = h_upd.all()
    return (_max_pk([row[0] for row in rows]), len(rows)) if rows else (None, 0)


async def _run_batch_with_retry(
    pool: Pool,
    spec: _BatchSpec,
    cursor: object | None,
) -> tuple[object | None, int]:
    attempt = 0
    while True:
        try:
            return await _run_single_batch(pool, spec, cursor)
        except Exception as exc:
            if sqlstate_of(exc) == "55P03" and attempt < _BACKFILL_RETRIES:
                attempt += 1
                await asyncio.sleep(_BACKFILL_RETRY_DELAY_S)
                continue
            raise


async def backfill_batches(
    pool: Pool,
    table: type[Table],
    *,
    where: BoolPredicate | None,
    values: Mapping[object, object],
    batch_size: int = 5_000,
    lock_timeout: str = "500ms",
    max_batches: int | None = None,
) -> int:
    """Update rows in bounded 1-RTT primary-key batches with 55P03 retry & fenced lease renewal."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    if max_batches is not None and max_batches < 1:
        raise ValueError("max_batches must be >= 1")
    pk_col, resolved_values = _resolve_backfill_targets(table, values)
    spec = _BatchSpec(
        table=table,
        pk_col=pk_col,
        where=where,
        resolved_values=resolved_values,
        batch_size=batch_size,
        lock_timeout=lock_timeout,
    )
    cursor: object | None = None
    total = 0
    batches_done = 0
    while max_batches is None or batches_done < max_batches:
        next_cursor, updated = await _run_batch_with_retry(pool, spec, cursor)
        if next_cursor is None:
            break
        cursor = next_cursor
        total += updated
        batches_done += 1
    return total
