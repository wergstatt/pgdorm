"""Constant-shape PK-ordered batched backfill helper with 55P03 lock-contention retry."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from pgdorm._pgdorm import LockNotAvailableError, RustExpr
from pgdorm.migrate._catalog import (
    MigrationError,
    pooler_search_path,
)
from pgdorm.migrate._exec._ledger import ACTIVE_LEASE, _renew_lease_query
from pgdorm.model import (
    ColBase,
    Expr,
    ExprBase,
    ParamRefBase,
    PgValue,
    Table,
)
from pgdorm.query import ResultRow, WriteWithQuery, cte, select, update, with_
from pgdorm.runtime import Pool, TxOptions

type BackfillValue = PgValue | ExprBase | ColBase | ParamRefBase

_MAX_LOCK_RETRIES = 5
_LOCK_RETRY_BASE_DELAY = 0.05


@dataclass(frozen=True, kw_only=True, slots=True)
class _BatchSpec[T: Table]:
    table: type[T]
    pk_col: ColBase
    where: Expr[bool]
    set_vals: dict[str, BackfillValue]
    batch_size: int
    lock_timeout: str


def _resolve_pk_column[T: Table](table: type[T]) -> ColBase:
    pk_names = table.__pg_pk_order__ or tuple(
        name for name, c in table.__pg_columns__.items() if c.primary_key
    )
    if len(pk_names) != 1:
        raise MigrationError(
            f"backfill_batches() requires a single-column primary key on {table.__name__}, "
            f"found {pk_names!r}"
        )
    return table.__pg_columns__[pk_names[0]]


def _normalize_values_mapping[T: Table](
    table: type[T], values: Mapping[ColBase | str, BackfillValue]
) -> dict[str, BackfillValue]:
    if not values:
        raise MigrationError("backfill_batches() requires a non-empty `values=` mapping")
    normalized: dict[str, BackfillValue] = {}
    for key, val in values.items():
        col_name = key.name if isinstance(key, ColBase) else key
        if col_name not in table.__pg_columns__:
            raise MigrationError(
                f"Unknown column {col_name!r} for backfill_batches() on {table.__name__}"
            )
        normalized[col_name] = val
    return normalized


def _pk_gt_expr(pk_col: ColBase, cursor: PgValue) -> Expr[bool]:
    return Expr(
        RustExpr.binary(
            pk_col._rust_col(),
            ">",
            RustExpr.param(pk_col._bind_value(cursor), pk_col.rust_pg_type),
        )
    )


def _pk_eq_cte_expr(pk_col: ColBase, cte_name: str) -> Expr[bool]:
    return Expr(
        RustExpr.binary(
            pk_col._rust_col(),
            "=",
            RustExpr.column(pk_col.name, cte_name),
        )
    )


def _build_batch_stmt[T: Table](
    spec: _BatchSpec[T], cursor: PgValue | None
) -> WriteWithQuery[ResultRow]:
    pred: Expr[bool] = (
        spec.where if cursor is None else (_pk_gt_expr(spec.pk_col, cursor) & spec.where)
    )
    claimed = cte(
        "claimed",
        select(spec.table)
        .columns(spec.pk_col)
        .where(pred)
        .order_by(spec.pk_col.asc())
        .limit(spec.batch_size)
        .for_update(),
    )
    return with_(
        claimed,
        query=update(spec.table)
        .from_(claimed)
        .set(**spec.set_vals)
        .where(_pk_eq_cte_expr(spec.pk_col, claimed.name))
        .returning(spec.pk_col),
    )


def _pk_greater(a: PgValue, b: PgValue) -> bool:
    if isinstance(a, int) and isinstance(b, int):
        return a > b
    if isinstance(a, str) and isinstance(b, str):  # pragma: no cover - non-int PK cursor
        return a > b
    if isinstance(a, UUID) and isinstance(b, UUID):  # pragma: no cover - non-int PK cursor
        return a > b
    if isinstance(a, date) and isinstance(b, date):  # pragma: no cover - non-int PK cursor
        return a > b
    raise TypeError(  # pragma: no cover - unsupported PK type guard
        f"Unsupported primary key cursor type for backfill_batches(): {type(a).__name__}"
    )


def _max_pk(pks: list[PgValue]) -> PgValue:
    best = pks[0]
    for item in pks[1:]:
        if _pk_greater(item, best):
            best = item
    return best


async def _run_one_batch[T: Table](
    pool: Pool,
    spec: _BatchSpec[T],
    cursor: PgValue | None,
    lease: tuple[int, int] | None,
) -> tuple[PgValue | None, int]:
    upd_stmt = _build_batch_stmt(spec, cursor)
    for attempt in range(1, _MAX_LOCK_RETRIES + 1):  # pragma: no branch
        try:
            async with (
                pool.transaction(
                    TxOptions(
                        local_settings={
                            "lock_timeout": spec.lock_timeout,
                            **pooler_search_path(pool),
                        }
                    )
                ) as tx,
                tx.pipeline(commit=True) as pipe,
            ):
                h_upd = pipe.add(upd_stmt)
                if lease is not None:
                    pipe.add(_renew_lease_query(lease[0], lease[1]))
            pks = [row[0] for row in h_upd.all()]
            if not pks:
                return None, 0
            return _max_pk(pks), len(pks)
        except LockNotAvailableError:
            if attempt >= _MAX_LOCK_RETRIES:
                raise
            await asyncio.sleep(_LOCK_RETRY_BASE_DELAY * attempt)
    raise AssertionError("unreachable")  # pragma: no cover


async def _run_batches[T: Table](
    pool: Pool,
    spec: _BatchSpec[T],
    *,
    max_batches: int | None,
) -> int:
    cursor: PgValue | None = None
    total_updated = 0
    batches_run = 0
    lease = ACTIVE_LEASE.get()
    while True:
        next_cursor, updated = await _run_one_batch(pool, spec, cursor, lease)
        if next_cursor is None:
            return total_updated
        cursor = next_cursor
        total_updated += updated
        batches_run += 1
        if max_batches is not None and batches_run >= max_batches:
            return total_updated


async def backfill_batches[T: Table](
    pool: Pool,
    table: type[T],
    *,
    where: Expr[bool],
    values: Mapping[ColBase | str, BackfillValue],
    batch_size: int = 5_000,
    lock_timeout: str = "500ms",
    max_batches: int | None = None,
) -> int:
    """Backfill rows in 1-RTT CTE PK-ordered batches with `55P03` retry and lease renewal."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if max_batches is not None and max_batches < 1:
        raise ValueError(f"max_batches must be >= 1 when set, got {max_batches}")
    spec = _BatchSpec(
        table=table,
        pk_col=_resolve_pk_column(table),
        where=where,
        set_vals=_normalize_values_mapping(table, values),
        batch_size=batch_size,
        lock_timeout=lock_timeout,
    )
    return await _run_batches(pool, spec, max_batches=max_batches)
