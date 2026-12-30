"""Immediate DDL execution (`apply_ddl`) with `LockPolicy` timeouts and retries."""

import asyncio
from collections.abc import Sequence

from pgdorm.migrate._catalog import MigrationLockError, MigrationPlan, MigrationStep
from pgdorm.migrate._exec._batch import (
    _group_steps,
    enqueue_step_on_pipeline,
    execute_step,
    is_pipelineable_step,
)
from pgdorm.migrate._exec._policy import LockPolicy
from pgdorm.migrate._exec._tx_batch import _is_lock_timeout_error, _unwrap_tx_failure
from pgdorm.migrate._plan import PlanOp, compile_plan, normalize_migration_ops
from pgdorm.model import func
from pgdorm.query import Select, select_expr
from pgdorm.runtime import Pool, PostgresError, Transaction


def _build_timeout_prelude(lock_policy: LockPolicy) -> Select[tuple[object, ...]]:
    return select_expr(
        func("set_config", "lock_timeout", lock_policy.lock_timeout, True),
        func("set_config", "statement_timeout", lock_policy.statement_timeout, True),
    ).allow_unprobeable(reason="DDL lock and statement timeout prelude")


def _build_save_and_set_prelude(lock_policy: LockPolicy) -> Select[tuple[object, ...]]:
    return select_expr(
        func("current_setting", "lock_timeout"),
        func("current_setting", "statement_timeout"),
        func("set_config", "lock_timeout", lock_policy.lock_timeout, True),
        func("set_config", "statement_timeout", lock_policy.statement_timeout, True),
    ).allow_unprobeable(reason="save and set transaction-local DDL timeouts")


def _build_restore_timeouts(prev_lock: str, prev_stmt: str) -> Select[tuple[object, ...]]:
    return select_expr(
        func("set_config", "lock_timeout", prev_lock, True),
        func("set_config", "statement_timeout", prev_stmt, True),
    ).allow_unprobeable(reason="restore transaction-local DDL timeouts")


def _can_pipeline_group(group_steps: Sequence[tuple[int, MigrationStep]]) -> bool:
    return bool(group_steps) and all(
        s.transactional and is_pipelineable_step(s) for _, s in group_steps
    )


async def _exec_pool_tx_group_once(
    pool: Pool,
    group_steps: Sequence[tuple[int, MigrationStep]],
    lock_policy: LockPolicy,
) -> None:
    prelude = _build_timeout_prelude(lock_policy)
    if _can_pipeline_group(group_steps):
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(prelude)
            for _, step in group_steps:
                enqueue_step_on_pipeline(pipe, step)
        return
    blamed = group_steps[0]
    async with pool.transaction() as tx:
        await tx.one(prelude)
        for idx, step in group_steps:
            blamed = (idx, step)
            try:
                await execute_step(tx, step)
            except PostgresError as exc:
                if _is_lock_timeout_error(exc):
                    raise MigrationLockError(
                        f"Lock timeout on {blamed[1].description}: {exc}"
                    ) from exc
                raise


async def _run_pool_tx_group(
    pool: Pool,
    group_steps: Sequence[tuple[int, MigrationStep]],
    lock_policy: LockPolicy,
) -> None:
    max_attempts = max(1, lock_policy.lock_retries)
    attempt = 0
    while True:
        try:
            await _exec_pool_tx_group_once(pool, group_steps, lock_policy)
        except MigrationLockError:
            if attempt + 1 < max_attempts:
                attempt += 1
                await asyncio.sleep(lock_policy.lock_retry_delay)
                continue
            raise
        except PostgresError as exc:
            cause, (_, step) = _unwrap_tx_failure(exc, group_steps)
            if not _is_lock_timeout_error(cause):
                raise
            if attempt + 1 < max_attempts:
                attempt += 1
                await asyncio.sleep(lock_policy.lock_retry_delay)
                continue
            raise MigrationLockError(f"Lock timeout on {step.description}: {cause}") from cause
        else:
            return


async def _run_pool_non_tx_step(pool: Pool, step: MigrationStep, lock_policy: LockPolicy) -> None:
    max_attempts = max(1, lock_policy.lock_retries)
    attempt = 0
    while True:
        try:
            await execute_step(pool, step)
        except PostgresError as exc:
            if not _is_lock_timeout_error(exc):
                raise
            if attempt + 1 < max_attempts:
                attempt += 1
                await asyncio.sleep(lock_policy.lock_retry_delay)
                continue
            raise MigrationLockError(f"Lock timeout on {step.description}: {exc}") from exc
        else:
            return


async def _run_in_caller_tx(
    tx: Transaction,
    steps: Sequence[MigrationStep],
    lock_policy: LockPolicy,
) -> None:
    if not steps:
        return
    saved = await tx.one(_build_save_and_set_prelude(lock_policy))
    prev_lock = str(saved[0])
    prev_stmt = str(saved[1])
    for step in steps:
        try:
            await execute_step(tx, step)
        except PostgresError as exc:
            if _is_lock_timeout_error(exc):
                raise MigrationLockError(f"Lock timeout on {step.description}: {exc}") from exc
            raise
    await tx.one(_build_restore_timeouts(prev_lock, prev_stmt))


async def apply_ddl(
    pool: Pool | Transaction,
    *ops: PlanOp,
    schema: str | None = None,
    online: bool = False,
    lock_policy: LockPolicy | None = None,
) -> MigrationPlan:
    """Compile and immediately execute typed `MigrationOp`s with `LockPolicy` timeouts."""
    eff_lock = lock_policy or LockPolicy()
    eff_schema = str(schema or pool.search_path or "public").split(",", 1)[0].strip()
    plan = compile_plan(
        normalize_migration_ops(ops), schema=eff_schema, title="apply_ddl", online=online
    )
    if not plan.steps:
        return plan
    if isinstance(pool, Transaction):
        await _run_in_caller_tx(pool, plan.steps, eff_lock)
        return plan
    for is_tx, group_steps in _group_steps(plan.steps):
        if is_tx:
            await _run_pool_tx_group(pool, group_steps, eff_lock)
        else:
            for _, step in group_steps:
                await _run_pool_non_tx_step(pool, step, eff_lock)
    return plan
