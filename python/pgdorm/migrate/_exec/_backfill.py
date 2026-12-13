"""Constant-shape PK-ordered batched backfill helper with 55P03 lock-contention retry."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm._pgdorm import LockNotAvailableError, RustExpr
from pgdorm.migrate._catalog import (
    EnumBackfillAction,
    MigrationError,
    pooler_search_path,
)
from pgdorm.migrate._exec._ledger import ACTIVE_LEASE, renew_lease
from pgdorm.model import (
    BigInt,
    Col,
    ColBase,
    Expr,
    ExprBase,
    Int4,
    ParamRefBase,
    PgValue,
    Table,
    cast,
    col,
    pk,
)
from pgdorm.query import select, update
from pgdorm.runtime import Pool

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
    from_source: type[Table] | None = None
    update_where: Expr[bool] | None = None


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


def _normalize_set_mapping[T: Table](
    table: type[T], values: Mapping[ColBase | str, BackfillValue]
) -> dict[str, BackfillValue]:
    if not values:
        raise MigrationError("backfill_batches() requires a non-empty `set=` mapping")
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


async def _run_one_batch[T: Table](
    pool: Pool,
    spec: _BatchSpec[T],
    cursor: PgValue | None,
) -> tuple[PgValue | None, int]:
    pred: Expr[bool] = (
        spec.where if cursor is None else (_pk_gt_expr(spec.pk_col, cursor) & spec.where)
    )
    pk_stmt = (
        select(spec.table)
        .columns(spec.pk_col)
        .where(pred)
        .order_by(spec.pk_col.asc())
        .limit(spec.batch_size)
        .for_update()
    )
    for attempt in range(1, _MAX_LOCK_RETRIES + 1):  # pragma: no branch
        try:
            async with pool.transaction(
                local_settings={"lock_timeout": spec.lock_timeout, **pooler_search_path(pool)}
            ) as tx:
                pks = [row[0] for row in await tx.all(pk_stmt)]
                if not pks:
                    return None, 0
                upd_pred: Expr[bool] = (
                    spec.pk_col._in_any_raw(pks)
                    if spec.update_where is None
                    else (spec.pk_col._in_any_raw(pks) & spec.update_where)
                )
                upd_stmt = update(spec.table).set(**spec.set_vals).where(upd_pred)
                if spec.from_source is not None:
                    upd_stmt = upd_stmt.from_(spec.from_source)
                updated_rows = await tx.all(upd_stmt.returning(spec.pk_col))
                return pks[-1], len(updated_rows)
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
    while True:
        next_cursor, updated = await _run_one_batch(pool, spec, cursor)
        if next_cursor is None:
            return total_updated
        cursor = next_cursor
        total_updated += updated
        batches_run += 1
        if (lease := ACTIVE_LEASE.get()) is not None:
            await renew_lease(pool, migration_id=lease[0], lease_seconds=lease[1])
        if max_batches is not None and batches_run >= max_batches:
            return total_updated


async def backfill_batches[T: Table](
    pool: Pool,
    table: type[T],
    *,
    where: Expr[bool],
    set: Mapping[ColBase | str, BackfillValue],  # noqa: A002
    batch_size: int = 5_000,
    lock_timeout: str = "500ms",
    max_batches: int | None = None,
) -> int:
    """Backfill rows in constant-shape PK-ordered batches with `55P03` retry and lease renewal."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if max_batches is not None and max_batches < 1:
        raise ValueError(f"max_batches must be >= 1 when set, got {max_batches}")
    spec = _BatchSpec(
        table=table,
        pk_col=_resolve_pk_column(table),
        where=where,
        set_vals=_normalize_set_mapping(table, set),
        batch_size=batch_size,
        lock_timeout=lock_timeout,
    )
    return await _run_batches(pool, spec, max_batches=max_batches)


async def backfill_enum_fk_batches(pool: Pool, action: EnumBackfillAction) -> int:
    """Execute a batched `BackfillEnumFk` step in one PK-ordered pass via `_run_batches`."""
    lookup_ns: dict[str, object] = {
        "__annotations__": {action.type_pk: Col[Int4], "code": Col[str]},
        action.type_pk: col(),
        "code": col(),
    }
    lookup_cls: type[Table] = type(
        "_EnumBackfillLookup", (Table,), lookup_ns, read_only=True, schema=action.type_schema
    )
    lookup_cls.__pg_table__ = action.type_table
    tt_alias = lookup_cls.alias("_tt")
    code_col_name = "code"
    tt_pk = tt_alias.__pg_columns__[action.type_pk]
    tt_code = tt_alias.__pg_columns__[code_col_name]

    target_ns: dict[str, object] = {
        "__annotations__": {
            action.pk_column: Col[BigInt],
            action.fk_col: Col[Int4 | None],
            action.old_col: Col[str | None],
        },
        action.pk_column: pk(),
        action.fk_col: col(default=None),
        action.old_col: col(default=None),
    }
    target_cls: type[Table] = type(
        "_EnumBackfillTarget", (Table,), target_ns, read_only=True, schema=action.schema
    )
    target_cls.__pg_table__ = action.table
    target_cls.__pg_read_only__ = False
    target_cls.__pg_pk_order__ = (action.pk_column,)
    fk_col_desc = target_cls.__pg_columns__[action.fk_col]
    old_col_desc = target_cls.__pg_columns__[action.old_col]
    spec = _BatchSpec(
        table=target_cls,
        pk_col=target_cls.__pg_columns__[action.pk_column],
        where=fk_col_desc.is_null(),
        set_vals={action.fk_col: tt_pk},
        batch_size=action.batch_size,
        lock_timeout=action.lock_timeout,
        from_source=tt_alias,
        update_where=cast(old_col_desc, "text", returns=str) == tt_code,
    )
    return await _run_batches(pool, spec, max_batches=None)
