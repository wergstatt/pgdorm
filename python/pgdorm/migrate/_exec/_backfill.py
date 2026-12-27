"""Keyset-batched online backfill helper (`backfill_batches`) with 55P03 retry and lease renewal."""

import asyncio
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog import MigrationError
from pgdorm.model import BoolPredicate, ColBase, Table, TableInfo
from pgdorm.runtime import Pool


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


ACTIVE_MIGRATION_RECORD_ID: ContextVar[int | None] = ContextVar(
    "pgdorm_active_migration_record_id", default=None
)
_BACKFILL_RETRIES = 5
_BACKFILL_RETRY_DELAY_S = 0.05
_BACKFILL_LEASE_TTL_S = 300.0


class _SupportsOrder(Protocol):
    def __lt__(self, other: Self, /) -> bool: ...
    def __gt__(self, other: Self, /) -> bool: ...


def _max_pk[T: _SupportsOrder](values: Sequence[T]) -> T:
    """Return the maximum primary-key cursor value from a non-empty batch."""
    return max(values)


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
    table: type[Table],
    pk_col: ColBase[object],
    where: BoolPredicate | None,
    resolved_values: dict[str, object],
    *,
    batch_size: int,
    lock_timeout: str,
) -> int:
    from pgdorm.migrate._exec._ledger import MigrationRecord  # noqa: PLC0415
    from pgdorm.model import func  # noqa: PLC0415
    from pgdorm.query import cte, select, select_expr, update  # noqa: PLC0415

    pk_name = pk_col.name
    batch = cte(
        "batch",
        select(table).columns(pk_col).where(where).order_by(pk_col).limit(batch_size).for_update(),
    )
    upd = update(table).from_(batch).set(**resolved_values).where(pk_col == batch.col(pk_name))
    active_rec_id = ACTIVE_MIGRATION_RECORD_ID.get()
    async with pool.pipeline() as pipe:
        pipe.add(
            select_expr(func("set_config", "lock_timeout", lock_timeout, True)).allow_unprobeable(
                reason="per-batch backfill lock_timeout configuration"
            )
        )
        h_upd = pipe.add(upd)
        if active_rec_id is not None:
            pipe.add(
                update(MigrationRecord)
                .set(lease_expires_at=datetime.now(UTC) + timedelta(seconds=_BACKFILL_LEASE_TTL_S))
                .where(MigrationRecord.migration_record_id == active_rec_id)
            )
    return int(h_upd.rows_affected)


async def _run_batch_with_retry(
    pool: Pool,
    table: type[Table],
    pk_col: ColBase[object],
    where: BoolPredicate | None,
    resolved_values: dict[str, object],
    *,
    batch_size: int,
    lock_timeout: str,
) -> int:
    attempt = 0
    while True:
        try:
            return await _run_single_batch(
                pool,
                table,
                pk_col,
                where,
                resolved_values,
                batch_size=batch_size,
                lock_timeout=lock_timeout,
            )
        except Exception as exc:
            if (
                isinstance(exc, _HasSqlstate)
                and exc.sqlstate == "55P03"
                and attempt < _BACKFILL_RETRIES
            ):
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
    """Update rows in bounded 1-RTT primary-key batches with 55P03 retry & lease renewal."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    if max_batches is not None and max_batches < 1:
        raise ValueError("max_batches must be >= 1")
    pk_col, resolved_values = _resolve_backfill_targets(table, values)
    total = 0
    batches_done = 0
    while max_batches is None or batches_done < max_batches:
        updated = await _run_batch_with_retry(
            pool,
            table,
            pk_col,
            where,
            resolved_values,
            batch_size=batch_size,
            lock_timeout=lock_timeout,
        )
        total += updated
        batches_done += 1
        if updated == 0:
            break
    return total
