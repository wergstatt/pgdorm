"""Non-transactional DDL step runner with session timeouts, retries, and lease fencing."""

import asyncio
import contextlib
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    DdlAction,
    MigrationLockError,
    MigrationStep,
)
from pgdorm.migrate._exec._batch import execute_step
from pgdorm.migrate._exec._ledger_queries import is_lease_running, set_lease_backend_pid
from pgdorm.migrate._exec._policy import LockPolicy
from pgdorm.model import func
from pgdorm.query import select_expr
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import Connection, Pool, PostgresError


class _LeaseLostError(Exception):
    def __init__(self, cause: Exception | None) -> None:
        super().__init__("Migration lease lost during non-transactional step")
        self.cause = cause


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


def _is_non_tx_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, _HasSqlstate) and exc.sqlstate == "55P03":
        return True
    return (
        isinstance(exc, _HasSqlstate)
        and exc.sqlstate == "57014"
        and "statement timeout" in str(exc).lower()
    )


async def _set_session_timeouts(step_pool: Pool, lock_timeout: str, statement_timeout: str) -> None:
    eng = step_pool._engine
    conn = await eng.acquire()
    try:
        session = Connection(conn, engine=eng, search_path=step_pool.search_path)
        await session.set_config("lock_timeout", lock_timeout)
        await session.set_config("statement_timeout", statement_timeout)
    finally:
        eng.release(conn)


async def _configure_non_tx_session(
    step_pool: Pool, lock_policy: LockPolicy
) -> tuple[int, str, str]:
    row = await step_pool.one(
        select_expr(
            func("pg_backend_pid", returns=int),
            func("current_setting", "lock_timeout", returns=str),
            func("current_setting", "statement_timeout", returns=str),
        )
    )
    await _set_session_timeouts(step_pool, lock_policy.lock_timeout, lock_policy.statement_timeout)
    return int(row[0]), str(row[1]), str(row[2])


async def _reset_non_tx_session(step_pool: Pool, orig_lock: str, orig_stmt: str) -> None:
    # Always restore session GUCs before closing `step_pool`: behind PgBouncer
    # transaction pooling, closing the client connection returns the backend server
    # connection to the pool without running DISCARD ALL.
    with contextlib.suppress(PostgresError, OSError, RuntimeError):
        await _set_session_timeouts(step_pool, orig_lock, orig_stmt)


async def _run_non_tx_attempts(
    pool: Pool,
    step_pool: Pool,
    rec_id: int,
    step: MigrationStep,
    *,
    lock_policy: LockPolicy,
    known_indexes: frozenset[tuple[str, str]] | None,
) -> None:
    max_attempts = max(1, lock_policy.lock_retries)
    attempt = 0
    eff_known = known_indexes
    while True:
        try:
            await execute_step(step_pool, step, known_invalid_indexes=eff_known)
            break
        except Exception as exc:
            if not await is_lease_running(pool, rec_id):
                raise _LeaseLostError(exc) from exc
            if _is_non_tx_timeout_error(exc):
                if attempt + 1 < max_attempts:
                    attempt += 1
                    eff_known = None
                    await asyncio.sleep(lock_policy.lock_retry_delay)
                    continue
                raise MigrationLockError(
                    f"Lock/statement timeout on step ({step.description}): {exc}"
                ) from exc
            raise
    if not await is_lease_running(pool, rec_id):
        raise _LeaseLostError(None)


async def _drop_unrecorded_concurrent_index(pool: Pool, action: DdlAction) -> None:
    if action.concurrent_index is None:
        return
    idx_sch, idx_name = action.concurrent_index
    drop_ddl = CompiledDdl.drop_index(idx_sch, idx_name, concurrently=True, if_exists=True)
    await pool._execute_ddl(drop_ddl)


async def exec_non_tx_ddl_step(
    pool: Pool,
    rec_id: int,
    step: MigrationStep,
    *,
    lock_policy: LockPolicy,
    known_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Execute a non-transactional DDL step with session timeouts, retries, and lease fencing."""
    assert isinstance(step.action, DdlAction)
    step_pool = await Pool.connect(
        pool.dsn,
        max_size=1,
        search_path=pool.search_path,
        pool_mode=pool.pool_mode,
        prepared_statements=pool.prepared_statements,
    )
    try:
        try:
            step_pid, orig_lock, orig_stmt = await _configure_non_tx_session(step_pool, lock_policy)
            try:
                if not await set_lease_backend_pid(pool, rec_id, step_pid):
                    raise MigrationLockError(
                        f"Migration lease for record {rec_id} was lost "
                        "before non-transactional step"
                    )
                await _run_non_tx_attempts(
                    pool,
                    step_pool,
                    rec_id,
                    step,
                    lock_policy=lock_policy,
                    known_indexes=known_indexes,
                )
            finally:
                await _reset_non_tx_session(step_pool, orig_lock, orig_stmt)
        finally:
            await step_pool.close()
    except _LeaseLostError as lost:
        await _drop_unrecorded_concurrent_index(pool, step.action)
        raise MigrationLockError(
            f"Migration lease for record {rec_id} was lost during non-transactional step"
        ) from lost.cause
