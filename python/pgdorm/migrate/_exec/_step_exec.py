"""Step grouping, hazard enforcement, and transactional/non-transactional execution."""

import asyncio
import time
from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    LockPolicy,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    UnsafeMigrationError,
    pooler_search_path,
)
from pgdorm.migrate._exec._batch import (
    HazardPolicy,
    ManagedScope,
    group_ledger_rows,
    introspect_for_tables,
    run_steps_committed,
)
from pgdorm.migrate._exec._ledger import (
    acquire_running,
    complete_migration,
    fail_migration,
    record_step,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.model import AnyTable
from pgdorm.runtime import Pool, Transaction

_LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"


async def execute_step(conn: Pool | Transaction, step: MigrationStep) -> None:
    """Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python)."""
    match step.action:
        case DdlAction(ddl=d):
            await conn._execute_ddl(d)
        case QueryAction(query=q):
            await conn._execute_compiled(q)
        case PythonAction(fn=fn):
            if isinstance(conn, Transaction):
                await fn(conn)
            else:
                async with conn.transaction() as tx:
                    await fn(tx)
        case _:
            assert_never(step.action)


def type_tables(tables: Sequence[AnyTable]) -> tuple[AnyTable, ...]:
    return tuple(
        t
        for t in tables
        if t.__pg_is_type_table__ and not t.__pg_abstract__ and not t.__pg_read_only__
    )


def _group_steps(
    steps: tuple[MigrationStep, ...],
) -> list[tuple[bool, list[tuple[int, MigrationStep]]]]:
    """Run all transactional DDL in one atomic tx per RunPython segment; defer CIC/VALIDATE."""
    groups: list[tuple[bool, list[tuple[int, MigrationStep]]]] = []
    seg_tx: list[tuple[int, MigrationStep]] = []
    seg_post: list[tuple[bool, list[tuple[int, MigrationStep]]]] = []

    def _flush_segment() -> None:
        nonlocal seg_tx, seg_post
        if seg_tx:
            groups.append((True, seg_tx))
            seg_tx = []
        if seg_post:
            groups.extend(seg_post)
            seg_post = []

    for idx, step in enumerate(steps):
        if isinstance(step.action, PythonAction):
            _flush_segment()
            groups.append((True, [(idx, step)]))
        elif not step.transactional:
            seg_post.append((False, [(idx, step)]))
        elif step.separate_tx:
            seg_post.append((True, [(idx, step)]))
        else:
            seg_tx.append((idx, step))
    _flush_segment()
    return groups


def enforce_hazards(
    plan: MigrationPlan,
    *,
    allow_destructive: bool,
    allow_breaking: bool,
) -> None:
    blocked = tuple(
        h
        for h in plan.hazards
        if (h.level is HazardLevel.DESTRUCTIVE and not allow_destructive)
        or (h.level is HazardLevel.BREAKING and not allow_breaking)
    )
    if blocked:
        lines = [f"Migration {plan.slug!r} ({plan.title}) blocked by safety hazards:"]
        for h in blocked:
            hint = f" ({h.suggestion})" if h.suggestion else ""
            lines.append(f"  - [{h.level.label.upper()}] {h.code}: {h.message}{hint}")
        raise UnsafeMigrationError("\n".join(lines), hazards=blocked)


async def _record_step_failure(
    pool: Pool,
    migration_id: int,
    idx: int,
    step: MigrationStep,
    duration_ms: int,
    detail: str,
) -> None:
    await record_step(
        pool,
        migration_id=migration_id,
        step_index=idx,
        step=step,
        status=MigrationStatusEnum.FAILED,
        duration_ms=duration_ms,
        error_detail=detail,
        event=(MigrationEventTypeEnum.STEP_FAIL, detail),
    )


async def _run_tx_group(
    pool: Pool,
    *,
    target_schema: str,
    migration_id: int,
    group: list[tuple[int, MigrationStep]],
    lock_policy: LockPolicy,
) -> None:
    needs_retry = any(step.retry_on_lock_timeout for _, step in group)
    attempts = max(1, lock_policy.lock_retries) if needs_retry else 1

    for attempt in range(1, attempts + 1):  # pragma: no branch - returns or raises in loop
        t0 = time.monotonic()
        try:
            async with pool.transaction(
                local_settings={
                    "lock_timeout": lock_policy.lock_timeout,
                    "statement_timeout": lock_policy.statement_timeout,
                    **pooler_search_path(pool),
                }
            ) as tx:
                await run_steps_committed(
                    tx,
                    [step for _, step in group],
                    ddl_lock_key=f"pgdorm_ddl:{target_schema}",
                    ledger=group_ledger_rows(migration_id, group),
                )
        except PostgresError as exc:
            if exc.sqlstate == _LOCK_NOT_AVAILABLE_SQLSTATE:
                if attempt < attempts:
                    await asyncio.sleep(lock_policy.lock_retry_delay * attempt)
                    continue
                failed_idx, failed_step = group[0]
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                await _record_step_failure(
                    pool, migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
                )
                raise MigrationLockError(
                    f"Lock timeout ({lock_policy.lock_timeout}) exceeded after {attempts} "
                    f"attempt(s) running {failed_step.description!r}: {exc}"
                ) from exc
            failed_idx, failed_step = group[0]
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await _record_step_failure(
                pool, migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
            )
            raise
        except BaseException as exc:  # pragma: no cover - defensive failure audit on cancellation
            failed_idx, failed_step = group[0]
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await _record_step_failure(
                pool, migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
            )
            raise
        else:
            return


async def _run_non_tx_step(
    pool: Pool,
    *,
    migration_id: int,
    idx: int,
    step: MigrationStep,
) -> None:
    t0 = time.monotonic()
    try:
        await execute_step(pool, step)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        await record_step(
            pool,
            migration_id=migration_id,
            step_index=idx,
            step=step,
            status=MigrationStatusEnum.APPLIED,
            duration_ms=elapsed_ms,
            event=(MigrationEventTypeEnum.STEP_OK, step.description),
        )
    except BaseException as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        await _record_step_failure(pool, migration_id, idx, step, elapsed_ms, str(exc))
        raise


_DEFAULT_HAZARD_POLICY = HazardPolicy()
_DEFAULT_LOCK_POLICY = LockPolicy()


async def execute_plan(
    pool: Pool,
    plan: MigrationPlan,
    *,
    scope: ManagedScope,
    mode: MigrationModeEnum,
    parent_version: str | None,
    hazards: HazardPolicy = _DEFAULT_HAZARD_POLICY,
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY,
) -> tuple[MigrationRecord, SchemaSnapshot]:
    enforce_hazards(
        plan,
        allow_destructive=hazards.allow_destructive,
        allow_breaking=hazards.allow_breaking,
    )
    started = time.monotonic()
    migration_id = await acquire_running(
        pool,
        target_schema=scope.target_schema,
        plan=plan,
        mode=mode,
        parent_version=parent_version,
        start_detail=f"Starting {mode.name.lower()} migration {plan.slug} ({plan.title})",
        lease_seconds=lock_policy.lease_seconds,
    )
    try:
        for is_tx, group in _group_steps(plan.steps):
            if is_tx:
                await _run_tx_group(
                    pool,
                    target_schema=scope.target_schema,
                    migration_id=migration_id,
                    group=group,
                    lock_policy=lock_policy,
                )
            else:
                idx, step = group[0]
                await _run_non_tx_step(pool, migration_id=migration_id, idx=idx, step=step)
        live_after = await introspect_for_tables(
            pool,
            scope.target_schema,
            scope.tables,
            scope.ignore_tables,
            scope.type_tables,
            schemas=scope.schemas,
        )
        total_ms = int((time.monotonic() - started) * 1000)
        rec = await complete_migration(
            pool,
            migration_id=migration_id,
            snapshot=live_after,
            duration_ms=total_ms,
            detail=f"Completed {len(plan.steps)} step(s)",
        )
    except BaseException as exc:
        total_ms = int((time.monotonic() - started) * 1000)
        await fail_migration(
            pool,
            migration_id=migration_id,
            duration_ms=total_ms,
            error_detail=str(exc),
        )
        raise
    else:
        return rec, live_after
