"""Per-pool knowledge that `_pgdorm` already has the current ledger layout.

The bootstrap stamps a fingerprint of the ledger layout into `_pgdorm.ledger_layout`. A pool that
has seen the current fingerprint skips both the per-read existence probe and the bootstrap's
locked re-introspection. A stale entry (someone dropped `_pgdorm`) surfaces as an undefined
table/schema/column error on the next ledger read, which forgets the entry and retries once.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable
from functools import cache
from uuid import UUID
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import PGDORM_SCHEMA, PgClass, PgNamespace, snapshot_from_tables
from pgdorm.migrate._exec._schema import PGDORM_LEDGER_TABLES, LedgerLayout
from pgdorm.query import insert, select
from pgdorm.runtime import ReadPool, Transaction

# undefined_table, invalid_schema_name, undefined_column: the ledger changed under this pool.
STALE_LEDGER_SQLSTATES = frozenset({"42P01", "3F000", "42703"})

_KNOWN_LAYOUT: WeakKeyDictionary[ReadPool, UUID] = WeakKeyDictionary()


@cache
def ledger_fingerprint() -> UUID:
    snapshot = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA).to_dict()
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())


def knows_current_layout(pool: ReadPool) -> bool:
    return _KNOWN_LAYOUT.get(pool) == ledger_fingerprint()


def remember_current_layout(pool: ReadPool) -> None:
    _KNOWN_LAYOUT[pool] = ledger_fingerprint()


def forget_layout(pool: ReadPool) -> None:
    _KNOWN_LAYOUT.pop(pool, None)


def is_stale_ledger_error(exc: PostgresError) -> bool:
    return exc.sqlstate in STALE_LEDGER_SQLSTATES


async def stamped_layout_is_current(pool: ReadPool) -> bool:
    """Read the stamp (1 RTT) and remember it when it matches; a missing ledger reads as stale."""
    try:
        row = await pool.one_or_none(select(LedgerLayout))
    except PostgresError as exc:
        if not is_stale_ledger_error(exc):  # pragma: no cover - non-ledger failures propagate
            raise
        return False
    if row is None or row.fingerprint != ledger_fingerprint():
        return False
    remember_current_layout(pool)
    return True


async def stamp_layout(tx: Transaction) -> None:
    stamp = LedgerLayout(ledger_layout_id=1, fingerprint=ledger_fingerprint())
    await tx.execute(
        insert(LedgerLayout)
        .values(stamp)
        .on_conflict_do_update(
            LedgerLayout.ledger_layout_id, update_cols=[LedgerLayout.fingerprint]
        )
    )


async def ledger_tables_exist(pool: ReadPool) -> bool:
    """Whether a ledger exists at all, stamped or not (a ledger written by an older pgdorm)."""
    if knows_current_layout(pool) or await stamped_layout_is_current(pool):
        return True
    rows = await pool.all(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace)
        .where((PgNamespace.nspname == PGDORM_SCHEMA) & (PgClass.relname == "migration"))
    )
    return bool(rows)


async def read_ledger[R](pool: ReadPool, read: Callable[[], Awaitable[R]], empty: R) -> R:
    """Run a ledger read, answering `empty` when no ledger exists (retrying once if stale)."""
    try:
        return await _read_if_present(pool, read, empty)
    except PostgresError as exc:
        if not is_stale_ledger_error(exc):  # pragma: no cover - non-ledger failures propagate
            raise
    forget_layout(pool)
    return await _read_if_present(pool, read, empty)


async def _read_if_present[R](pool: ReadPool, read: Callable[[], Awaitable[R]], empty: R) -> R:
    return await read() if await ledger_tables_exist(pool) else empty
