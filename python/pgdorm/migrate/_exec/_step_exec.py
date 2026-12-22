"""Plan execution orchestrator with lock-timeout retry, lease renewal, and step resumption."""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Self

from pgdorm._pgdorm import PoolTimeoutError, PostgresError
from pgdorm.migrate._catalog import (
    LockPolicy,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationStatusEnum,
    MigrationStep,
    SchemaSnapshot,
    pooler_search_path,
)
from pgdorm.migrate._exec._batch import (
    SKIPPED_NN_CONSTRAINTS,
    group_ledger_rows,
    run_steps_committed,
)
from pgdorm.migrate._exec._ledger import (
    ACTIVE_LEASE,
    _renew_lease_query,
    acquire_running,
    complete_migration,
    fail_migration,
    record_step,
    record_step_with_lease,
)
from pgdorm.migrate._exec._policy import (
    ManagedScope,
    PlanExecutionSpec,
    StepRecordEvent,
    introspect_scope,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._exec._step_groups import (
    StepGroup,
    enforce_hazards,
    execute_step,
    group_steps,
)
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.runtime import Pool, Transaction, TxOptions

_LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"
_group_steps = group_steps

__all__ = [
    "SKIPPED_NN_CONSTRAINTS",
    "_group_steps",
    "enforce_hazards",
    "execute_plan",
    "execute_step",
]


class _LeaseHeartbeat:
    """Periodic background lease renewer for long-running migration steps (`max_size > 1`)."""

    __slots__ = ("_interval", "_lease_seconds", "_pool", "_record_id", "_task", "stolen")

    def __init__(self, pool: Pool, migration_record_id: int, lease_seconds: int) -> None:
        self._pool = pool
        self._record_id = migration_record_id
        self._lease_seconds = lease_seconds
        self._interval = max(0.25, lease_seconds / 3.0)
        self._task: asyncio.Task[None] | None = None
        self.stolen = False

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                affected = await self._pool.execute(
                    _renew_lease_query(self._record_id, self._lease_seconds)
                )
            except PoolTimeoutError:
                continue
            if affected == 0:
                self.stolen = True
                return

    def check_alive(self) -> None:
        if self.stolen:
            raise MigrationLockError(
                f"Migration lease for record {self._record_id} was lost or reclaimed"
            )

    async def __aenter__(self) -> Self:
        if self._lease_seconds > 0 and self._pool.stats().max_size > 1:
            self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


async def _record_step_failure(
    pool: Pool,
    *,
    migration_record_id: int,
    step_index: int,
    step: MigrationStep,
    duration_ms: int,
    detail: str,
) -> None:
    await record_step(
        pool,
        record=StepRecordEvent(
            migration_record_id=migration_record_id,
            step_index=step_index,
            step=step,
            status=MigrationStatusEnum.FAILED,
            duration_ms=duration_ms,
            event_type=MigrationEventTypeEnum.STEP_FAIL,
            detail=detail,
            error_detail=detail,
        ),
    )


async def _run_tx_group(
    pool: Pool,
    *,
    scope: ManagedScope,
    migration_record_id: int,
    group: list[tuple[int, MigrationStep]],
    lock_policy: LockPolicy,
    pre_commit: Callable[[Transaction], Awaitable[None]] | None = None,
) -> None:
    lock_schemas = tuple(scope.schemas) if scope.schemas else ()
    attempts = max(1, lock_policy.lock_retries)

    for attempt in range(1, attempts + 1):  # pragma: no branch - returns or raises in loop
        t0 = time.monotonic()
        failed_step_ref = [group[0]]
        try:
            async with (
                _LeaseHeartbeat(pool, migration_record_id, lock_policy.lease_seconds) as hb,
                pool.transaction(
                    TxOptions(
                        local_settings={
                            "lock_timeout": lock_policy.lock_timeout,
                            "statement_timeout": lock_policy.statement_timeout,
                            **pooler_search_path(pool),
                        }
                    )
                ) as tx,
            ):
                await run_steps_committed(
                    tx,
                    group,
                    target_schema=scope.target_schema,
                    lock_schemas=lock_schemas,
                    ledger=group_ledger_rows(migration_record_id, group),
                    pre_commit=pre_commit,
                    failed_step_ref=failed_step_ref,
                )
                hb.check_alive()
        except BaseException as exc:
            is_lock = (
                isinstance(exc, PostgresError) and exc.sqlstate == _LOCK_NOT_AVAILABLE_SQLSTATE
            )
            if is_lock and attempt < attempts:
                await asyncio.sleep(lock_policy.lock_retry_delay * attempt)
                continue
            failed_idx, failed_step = failed_step_ref[0]
            await _record_step_failure(
                pool,
                migration_record_id=migration_record_id,
                step_index=failed_idx,
                step=failed_step,
                duration_ms=int((time.monotonic() - t0) * 1000),
                detail=str(exc),
            )
            if is_lock:
                raise MigrationLockError(
                    f"Lock timeout ({lock_policy.lock_timeout}) exceeded after {attempts} "
                    f"attempt(s) running {failed_step.description!r}: {exc}"
                ) from exc
            raise
        else:
            return


async def _run_non_tx_step(
    pool: Pool,
    *,
    migration_record_id: int,
    idx: int,
    step: MigrationStep,
    lease_seconds: int = 300,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    t0 = time.monotonic()
    token = ACTIVE_LEASE.set((migration_record_id, lease_seconds))
    try:
        async with _LeaseHeartbeat(pool, migration_record_id, lease_seconds) as hb:
            await execute_step(pool, step, known_invalid_indexes=known_invalid_indexes)
        hb.check_alive()
        await record_step_with_lease(
            pool,
            record=StepRecordEvent(
                migration_record_id=migration_record_id,
                step_index=idx,
                step=step,
                status=MigrationStatusEnum.APPLIED,
                duration_ms=int((time.monotonic() - t0) * 1000),
                event_type=MigrationEventTypeEnum.STEP_OK,
                detail=step.description,
            ),
            lease_seconds=lease_seconds,
        )
    except BaseException as exc:
        await _record_step_failure(
            pool,
            migration_record_id=migration_record_id,
            step_index=idx,
            step=step,
            duration_ms=int((time.monotonic() - t0) * 1000),
            detail=str(exc),
        )
        raise
    finally:
        ACTIVE_LEASE.reset(token)


async def _record_skipped_group(
    pool: Pool,
    *,
    migration_record_id: int,
    group: Sequence[tuple[int, MigrationStep]],
) -> None:
    if not group:  # pragma: no cover - callers only pass non-empty groups
        return
    steps_ins, events_ins = group_ledger_rows(
        migration_record_id,
        group,
        event_type=MigrationEventTypeEnum.STEP_SKIP,
        zero_duration=True,
    )
    async with pool.pipeline() as pipe:
        pipe.add(steps_ins)
        pipe.add(events_ins)


async def _run_plan_groups(
    pool: Pool,
    groups: Sequence[StepGroup],
    *,
    spec: PlanExecutionSpec,
    migration_record_id: int,
    pre_commit: Callable[[Transaction], Awaitable[None]] | None,
) -> None:
    lock_policy = spec.policy.lock_policy
    for is_tx, group in groups:
        if all(idx in spec.already_applied_steps for idx, _ in group):
            await _record_skipped_group(pool, migration_record_id=migration_record_id, group=group)
            continue
        if is_tx:
            await _run_tx_group(
                pool,
                scope=spec.scope,
                migration_record_id=migration_record_id,
                group=group,
                lock_policy=lock_policy,
                pre_commit=pre_commit,
            )
        else:
            idx, step = group[0]
            await _run_non_tx_step(
                pool,
                migration_record_id=migration_record_id,
                idx=idx,
                step=step,
                lease_seconds=lock_policy.lease_seconds,
                known_invalid_indexes=spec.scope.known_invalid_indexes,
            )


async def execute_plan(
    pool: Pool,
    plan: MigrationPlan,
    *,
    spec: PlanExecutionSpec,
) -> tuple[MigrationRecord, SchemaSnapshot]:
    """Execute a compiled `MigrationPlan` against `pool` with full ledger tracking."""
    policy = spec.policy
    scope = spec.scope
    enforce_hazards(
        plan, allow_destructive=policy.allow_destructive, allow_breaking=policy.allow_breaking
    )
    started = time.monotonic()
    migration_record_id = await acquire_running(
        pool,
        target_schema=scope.target_schema,
        plan=plan,
        mode=spec.mode,
        parent_version=spec.parent_version,
        start_detail=f"Starting {spec.mode.name.lower()} migration {plan.slug} ({plan.title})",
        lease_seconds=policy.lock_policy.lease_seconds,
        verify_parent=True,
    )
    live_after: SchemaSnapshot | None = None
    try:
        groups = group_steps(plan.steps)
        remaining = [
            (is_tx, grp)
            for is_tx, grp in groups
            if not all(idx in spec.already_applied_steps for idx, _ in grp)
        ]
        verify_in_tx = spec.verify_after is not None and len(remaining) == 1 and remaining[0][0]

        async def _verify_pre_commit(tx: Transaction) -> None:
            nonlocal live_after
            assert spec.verify_after is not None
            live_after = await introspect_scope(tx, scope)
            spec.verify_after(live_after)

        token = SKIPPED_NN_CONSTRAINTS.set(set())
        try:
            await _run_plan_groups(
                pool,
                groups,
                spec=spec,
                migration_record_id=migration_record_id,
                pre_commit=_verify_pre_commit if verify_in_tx else None,
            )
        finally:
            SKIPPED_NN_CONSTRAINTS.reset(token)

        if live_after is None:
            live_after = await introspect_scope(pool, scope)
            if spec.verify_after is not None:
                spec.verify_after(live_after)
        rec = await complete_migration(
            pool,
            migration_record_id=migration_record_id,
            snapshot=live_after,
            duration_ms=int((time.monotonic() - started) * 1000),
            detail=f"Completed {len(plan.steps)} step(s)",
        )
    except BaseException as exc:
        await fail_migration(
            pool,
            migration_record_id=migration_record_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            error_detail=str(exc),
        )
        raise
    else:
        return rec, live_after
