"""PostgreSQL SAVEPOINT async context manager with nested on_commit and temp-table scoping."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from types import TracebackType
from typing import Protocol

from pgdorm.runtime._exec._exec_helpers import OnCommitCb
from pgdorm.runtime._primitives import (
    OnCommitError,
    PgConnection,
    RetryablePgError,
    RetryPolicy,
    SubtransactionLimitError,
    TxOptions,
    WireStmt,
    WireStmtResult,
    duration_to_seconds,
    next_global_tx_id,
    reset_retry_tx_ctx,
    set_retry_tx_ctx,
)


def _backoff_seconds(attempt: int, base_delay: float, max_delay: float) -> float:
    if base_delay <= 0.0:
        return 0.0
    raw = base_delay * (2**attempt)
    return min(max_delay, raw) if max_delay > 0.0 else raw


async def _sleep_backoff(attempt: int, base_delay: float, max_delay: float) -> None:
    delay = _backoff_seconds(attempt, base_delay, max_delay)
    if delay > 0.0:
        await asyncio.sleep(delay)


async def run_retry_transaction[TxT, R](
    tx_factory: Callable[[], AbstractAsyncContextManager[TxT]],
    fn: Callable[[TxT], Awaitable[R]],
    *,
    retry: RetryPolicy | None = None,
) -> R:
    """Execute `fn(tx)` inside a transaction, retrying ONLY pre-commit RetryablePgError."""
    if retry is not None and not isinstance(retry, RetryPolicy):
        raise TypeError(f"retry must be a RetryPolicy instance, got {type(retry).__name__}")
    policy = retry or RetryPolicy()
    base_delay = duration_to_seconds(policy.base_delay) or 0.0
    max_delay = duration_to_seconds(policy.max_delay) or 0.0

    tx_id = next_global_tx_id()
    attempt = 0
    while True:
        tok = set_retry_tx_ctx(tx_id, attempt + 1)
        try:
            async with tx_factory() as tx:
                reset_retry_tx_ctx(tok)
                tok = None
                return await fn(tx)
        except OnCommitError:
            raise
        except RetryablePgError:
            if attempt + 1 >= policy.max_attempts:
                raise
            await _sleep_backoff(attempt, base_delay, max_delay)
            attempt += 1
        finally:
            if tok is not None:
                reset_retry_tx_ctx(tok)


class _SavepointTx(Protocol):
    _aborted: bool
    _on_commit_cbs: list[OnCommitCb]
    _options: TxOptions
    _pending_temp_tables: set[str]
    _savepoint_count: int
    _savepoint_depth: int
    _tx_temp_tables: set[str]

    @property
    def _conn(self) -> PgConnection: ...
    def _require_open(self) -> None: ...
    async def _drain_active_stream(self) -> None: ...
    async def _ensure_begun_and_exec(self, stmts: list[WireStmt]) -> Sequence[WireStmtResult]: ...
    async def _exec_raw(self, stmts: list[WireStmt]) -> Sequence[WireStmtResult]: ...


class Savepoint:
    """Async context manager wrapping a PostgreSQL SAVEPOINT with nested on_commit scoping."""

    __slots__ = (
        "_name",
        "_parent_cb_len",
        "_saved_pending_temps",
        "_saved_tx_temps",
        "_tx",
    )

    def __init__(self, tx: _SavepointTx, name: str) -> None:
        self._tx = tx
        self._name = name
        self._parent_cb_len = 0
        self._saved_pending_temps: set[str] = set()
        self._saved_tx_temps: set[str] = set()

    async def __aenter__(self) -> str:
        self._tx._require_open()
        await self._tx._drain_active_stream()
        if self._tx._savepoint_count >= self._tx._options.max_savepoints:
            raise SubtransactionLimitError(
                f"PostgreSQL subtransaction limit exceeded "
                f"(max_savepoints={self._tx._options.max_savepoints})"
            )
        self._tx._savepoint_count += 1
        self._tx._savepoint_depth += 1
        self._parent_cb_len = len(self._tx._on_commit_cbs)
        self._saved_pending_temps = set(self._tx._pending_temp_tables)
        self._saved_tx_temps = set(self._tx._tx_temp_tables)
        try:
            await self._tx._ensure_begun_and_exec(
                [WireStmt(sql=f"SAVEPOINT {self._name}", cacheable=False)]
            )
        except BaseException:
            self._tx._savepoint_depth -= 1
            raise
        return self._name

    def _restore_tx_state(self) -> None:
        del self._tx._on_commit_cbs[self._parent_cb_len :]
        self._tx._pending_temp_tables = self._saved_pending_temps
        self._tx._tx_temp_tables = self._saved_tx_temps

    async def _unwind_on_error(self) -> None:
        try:
            await self._tx._drain_active_stream()
        except Exception:  # noqa: BLE001 — never mask original unwinding exception
            self._tx._conn.poisoned = True
        except BaseException:
            self._tx._conn.poisoned = True
            raise
        self._restore_tx_state()
        if self._tx._aborted or self._tx._conn.is_closed or self._tx._conn.poisoned:
            return
        try:
            await self._tx._exec_raw(
                [
                    WireStmt(sql=f"ROLLBACK TO SAVEPOINT {self._name}", cacheable=False),
                    WireStmt(sql=f"RELEASE SAVEPOINT {self._name}", cacheable=False),
                ]
            )
        except Exception:  # noqa: BLE001 — discard broken conn; preserve original exc
            self._tx._aborted = True
            self._tx._conn.poisoned = True
        except BaseException:
            self._tx._aborted = True
            self._tx._conn.poisoned = True
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._tx._savepoint_depth = max(0, self._tx._savepoint_depth - 1)
        if exc_type is not None:
            await self._unwind_on_error()
            return
        await self._tx._drain_active_stream()
        if self._tx._aborted:
            self._restore_tx_state()
            return
        await self._tx._exec_raw([WireStmt(sql=f"RELEASE SAVEPOINT {self._name}", cacheable=False)])
