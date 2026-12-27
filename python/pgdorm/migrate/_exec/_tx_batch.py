"""Transactional step-group batching, lock-timeout retries, step attribution, and heartbeat."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol, Self, runtime_checkable

from pgdorm.migrate._catalog import (
    DdlAction,
    DriftError,
    DriftReport,
    MigrationError,
    MigrationLockError,
    MigrationStep,
    QueryAction,
    introspect_schemas,
)
from pgdorm.migrate._exec._batch import execute_step
from pgdorm.migrate._exec._ledger import (
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
    MigrationStepRecord,
    record_step_event,
)
from pgdorm.migrate._exec._policy import LockPolicy, StepRecordEvent
from pgdorm.migrate._plan import Migration
from pgdorm.migrate.enums import MigrationEventTypeEnum, MigrationStatusEnum
from pgdorm.model import ExprBase, func
from pgdorm.query import CompiledQuery, insert, insert_many, select_expr, update
from pgdorm.runtime import Pool, PostgresError, Transaction

_LOG = logging.getLogger(__name__)


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


@runtime_checkable
class _HasStmtIndex(Protocol):
    stmt_index: int | None


@dataclass(frozen=True, kw_only=True, slots=True)
class AfterHashCheck:
    """In-transaction post-DDL canonical snapshot hash verification specification."""

    schema: str
    version: str
    schemas: tuple[str, ...]
    expected_hash: str
    ignore_tables: frozenset[str] = frozenset()
    tracked_roles: frozenset[str] = frozenset()
    expected_extensions: tuple[str, ...] = ()


class LeaseHeartbeat:
    """Background lease renewer that detects reclaimed/stolen leases and tolerates pool spikes."""

    __slots__ = ("_interval", "_lease_seconds", "_lost", "_owner", "_pool", "_rec_id", "_task")

    def __init__(self, pool: Pool, rec_id: int, *, owner: str, lease_seconds: int) -> None:
        self._pool = pool
        self._rec_id = rec_id
        self._owner = owner
        self._lease_seconds = lease_seconds
        self._interval = max(0.15, min(lease_seconds / 3.0, 30.0)) if lease_seconds > 0 else 0.0
        self._lost = False
        self._task: asyncio.Task[None] | None = None

    def check_alive(self) -> None:
        if self._lost:
            raise MigrationLockError(
                f"Migration lease for record {self._rec_id} was lost or reclaimed"
            )

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            new_exp = datetime.now(UTC) + timedelta(seconds=self._lease_seconds)
            try:
                updated = await self._pool.execute(
                    update(MigrationRecord)
                    .set(lease_expires_at=new_exp)
                    .where(
                        MigrationRecord.migration_record_id == self._rec_id,
                        MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
                        MigrationRecord.locked_by == self._owner,
                    )
                )
            except (PostgresError, OSError, RuntimeError) as exc:
                _LOG.debug("Lease heartbeat renewal transient error: %s", exc)
                continue
            if updated == 0:
                self._lost = True
                return

    async def __aenter__(self) -> Self:
        if self._interval > 0:
            self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def _build_prelude_stmt(lock_policy: LockPolicy, managed_schemas: tuple[str, ...]) -> object:
    exprs: list[ExprBase] = [
        func("set_config", "lock_timeout", lock_policy.lock_timeout, True),
        func("set_config", "statement_timeout", lock_policy.statement_timeout, True),
    ]
    for sch in sorted(dict.fromkeys(managed_schemas)):
        exprs.append(func("pg_advisory_xact_lock", func("hashtext", f"pgdorm:ddl:{sch}")))
    return select_expr(*exprs).allow_unprobeable(
        reason="migration lock/statement timeouts and advisory locks"
    )


def _make_step_record(
    rec_id: int, step_idx: int, step: MigrationStep, dur_ms: int
) -> MigrationStepRecord:
    return MigrationStepRecord(
        migration_record_id=rec_id,
        step_index=step_idx,
        op_kind=step.op_kind,
        target_table=step.target_table,
        sql_text=step.sql,
        lock_mode_type_id=int(step.lock_mode),
        hazard_level_type_id=int(step.hazard_level),
        transactional=step.transactional,
        migration_status_type_id=int(MigrationStatusEnum.APPLIED),
        duration_ms=dur_ms,
    )


def _make_step_event(rec_id: int, step_idx: int, dur_ms: int) -> MigrationEventRecord:
    return MigrationEventRecord(
        migration_record_id=rec_id,
        migration_event_type_id=int(MigrationEventTypeEnum.STEP_OK),
        step_index=step_idx,
        duration_ms=dur_ms,
    )


def _step_record_insert(rec_id: int, step_idx: int, step: MigrationStep, dur_ms: int) -> object:
    return insert(MigrationStepRecord).values(_make_step_record(rec_id, step_idx, step, dur_ms))


def _step_event_insert(rec_id: int, step_idx: int, dur_ms: int) -> object:
    return insert(MigrationEventRecord).values(_make_step_event(rec_id, step_idx, dur_ms))


def _can_pipeline_group(group_steps: Sequence[tuple[int, MigrationStep]]) -> bool:
    for _, step in group_steps:
        if isinstance(step.action, DdlAction):
            if step.op_kind == "create_role":
                return False
        elif not isinstance(step.action, QueryAction):
            return False
    return True


def _pick_blamed_step(
    group_steps: Sequence[tuple[int, MigrationStep]], stmt_index: int | None
) -> tuple[int, MigrationStep]:
    if stmt_index is not None and 1 <= stmt_index <= len(group_steps):
        return group_steps[stmt_index - 1]
    return group_steps[0]


async def _verify_after_hash_in_tx(tx: Transaction, check: AfterHashCheck) -> str:
    live_in_tx = await introspect_schemas(
        tx,
        check.schemas,
        primary_schema=check.schema,
        ignore_tables=check.ignore_tables,
        tracked_roles=check.tracked_roles,
    )
    actual_h = live_in_tx.canonical_hash()
    alt_h = replace(live_in_tx, extensions=check.expected_extensions).canonical_hash()
    if check.expected_hash not in (actual_h, alt_h):
        raise DriftError(
            f"Snapshot hash mismatch after migration '{check.version}': "
            f"expected {check.expected_hash[:12]}, got {actual_h[:12]}",
            report=DriftReport(
                schema=check.schema,
                items=(),
                has_baseline=True,
                recorded_hash=check.expected_hash,
                live_hash=actual_h,
            ),
        )
    return actual_h


async def _exec_pipelined_attempt(
    pool: Pool,
    rec_id: int,
    group_steps: Sequence[tuple[int, MigrationStep]],
    *,
    lock_policy: LockPolicy,
    managed_schemas: tuple[str, ...],
    after_check: AfterHashCheck | None,
) -> str | None:
    prelude = _build_prelude_stmt(lock_policy, managed_schemas)
    async with pool.transaction() as tx:
        async with tx.pipeline(commit=after_check is None) as pipe:
            pipe.add(prelude)  # ty: ignore[invalid-argument-type]
            for _, step in group_steps:
                if isinstance(step.action, DdlAction):
                    cq = CompiledQuery(
                        sql=step.action.ddl.sql, params=(), op_tag="ddl", cacheable=False
                    )
                    pipe._enqueue(None, cq, with_handle=False)
                else:
                    assert isinstance(step.action, QueryAction)
                    pipe._enqueue(None, step.action.query, with_handle=False)
            if len(group_steps) == 1:
                idx, step = group_steps[0]
                pipe.add(_step_record_insert(rec_id, idx, step, 0))  # ty: ignore[invalid-argument-type]
                pipe.add(_step_event_insert(rec_id, idx, 0))  # ty: ignore[invalid-argument-type]
            else:
                step_rows = [_make_step_record(rec_id, idx, step, 0) for idx, step in group_steps]
                event_rows = [_make_step_event(rec_id, idx, 0) for idx, _ in group_steps]
                pipe.add(insert_many(MigrationStepRecord, step_rows))
                pipe.add(insert_many(MigrationEventRecord, event_rows))
        if after_check is not None:
            return await _verify_after_hash_in_tx(tx, after_check)
    return None


class _SeqStepFailureError(Exception):
    def __init__(self, blamed: tuple[int, MigrationStep], cause: Exception) -> None:
        super().__init__(str(cause))
        self.blamed = blamed
        self.cause = cause


async def _exec_sequential_attempt(
    pool: Pool,
    rec_id: int,
    group_steps: Sequence[tuple[int, MigrationStep]],
    *,
    lock_policy: LockPolicy,
    managed_schemas: tuple[str, ...],
    after_check: AfterHashCheck | None,
) -> str | None:
    prelude = _build_prelude_stmt(lock_policy, managed_schemas)
    blamed = group_steps[0]
    try:
        async with pool.transaction() as tx:
            await tx.one(prelude)  # ty: ignore[invalid-argument-type]
            last_pos = len(group_steps) - 1
            for pos, (idx, step) in enumerate(group_steps):
                blamed = (idx, step)
                t0 = time.monotonic()
                await execute_step(tx, step)
                dur = int((time.monotonic() - t0) * 1000)
                fuse_commit = pos == last_pos and after_check is None
                async with tx.pipeline(commit=fuse_commit) as pipe:
                    pipe.add(_step_record_insert(rec_id, idx, step, dur))  # ty: ignore[invalid-argument-type]
                    pipe.add(_step_event_insert(rec_id, idx, dur))  # ty: ignore[invalid-argument-type]
            if after_check is not None:
                return await _verify_after_hash_in_tx(tx, after_check)
    except Exception as exc:
        raise _SeqStepFailureError(blamed, exc) from exc
    return None


async def _record_and_raise_failure(
    pool: Pool,
    rec_id: int,
    blamed: tuple[int, MigrationStep],
    exc: Exception,
    *,
    is_lock_timeout: bool,
) -> None:
    b_idx, b_step = blamed
    detail = (
        f"Lock timeout on step {b_idx} ({b_step.description}): {exc}"
        if is_lock_timeout
        else str(exc)
    )
    await record_step_event(
        pool,
        StepRecordEvent(
            migration_record_id=rec_id,
            step_index=b_idx,
            step=b_step,
            status=MigrationStatusEnum.FAILED,
            duration_ms=0,
            event_type=MigrationEventTypeEnum.STEP_FAIL,
            error_detail=detail,
        ),
    )
    if is_lock_timeout:
        raise MigrationLockError(detail) from exc
    raise exc


def _is_lock_timeout_error(exc: Exception) -> bool:
    return isinstance(exc, _HasSqlstate) and exc.sqlstate == "55P03"


def _unwrap_tx_failure(
    exc: Exception, group_steps: Sequence[tuple[int, MigrationStep]]
) -> tuple[Exception, tuple[int, MigrationStep]]:
    if isinstance(exc, _SeqStepFailureError):
        return exc.cause, exc.blamed
    stmt_idx = exc.stmt_index if isinstance(exc, _HasStmtIndex) else None
    return exc, _pick_blamed_step(group_steps, stmt_idx)


async def run_tx_step_group(
    pool: Pool,
    rec_id: int,
    group_steps: Sequence[tuple[int, MigrationStep]],
    *,
    lock_policy: LockPolicy,
    managed_schemas: tuple[str, ...],
    after_check: AfterHashCheck | None = None,
) -> str | None:
    """Execute one transactional step group atomically with lock-timeout retry & exact blame."""
    max_attempts = max(1, lock_policy.lock_retries)
    runner = (
        _exec_pipelined_attempt if _can_pipeline_group(group_steps) else _exec_sequential_attempt
    )
    attempt = 0
    while True:
        try:
            return await runner(
                pool,
                rec_id,
                group_steps,
                lock_policy=lock_policy,
                managed_schemas=managed_schemas,
                after_check=after_check,
            )
        except (
            _SeqStepFailureError,
            PostgresError,
            MigrationError,
            OSError,
            RuntimeError,
            ValueError,
            TypeError,
        ) as exc:
            cause, blamed = _unwrap_tx_failure(exc, group_steps)
            is_lock = _is_lock_timeout_error(cause)
            if is_lock and attempt + 1 < max_attempts:
                attempt += 1
                await asyncio.sleep(lock_policy.lock_retry_delay)
                continue
            await _record_and_raise_failure(pool, rec_id, blamed, cause, is_lock_timeout=is_lock)


_CIC_DEPENDENT_KINDS: frozenset[str] = frozenset(
    {"add_unique", "add_primary_key", "drop_index", "rename_index", "reindex_index"}
)
_CIC_TABLE_MUT_KINDS: frozenset[str] = frozenset(
    {"rename_column", "rename_table", "drop_column", "drop_table", "alter_column_type"}
)


def _validate_migration_entries(
    migrations: Sequence[object], *, caller: str
) -> tuple[Migration, ...]:
    out: list[Migration] = []
    for idx, entry in enumerate(migrations):
        if isinstance(entry, MigrationRecord):
            raise TypeError(
                f"{caller} migrations[{idx}] is a persisted MigrationRecord returned by "
                "baseline_schema() / sync_schema(), not a pgdm.Migration definition."
            )
        if not isinstance(entry, Migration):
            raise TypeError(
                f"{caller} migrations[{idx}] must be a pgdm.Migration definition, "
                f"got {type(entry).__name__}."
            )
        out.append(entry)
    return tuple(out)


def _require_rw_pool(pool: object) -> None:
    if not (hasattr(pool, "transaction") and hasattr(pool, "execute")):
        raise TypeError(
            f"Expected a read-write Pool or TestDB connection, got {type(pool).__name__}"
        )


def _hoist_transactional_before_cic(steps: Sequence[MigrationStep]) -> list[MigrationStep]:
    """Keep transactional DDL atomic before non-dependent CREATE INDEX CONCURRENTLY steps."""
    cic_tables = {
        s.target_table.split(".", 1)[-1]
        for s in steps
        if not s.transactional and s.op_kind == "create_index" and s.target_table
    }
    if not cic_tables or any(s.op_kind in _CIC_DEPENDENT_KINDS for s in steps):
        return list(steps)
    if any(
        s.op_kind in _CIC_TABLE_MUT_KINDS
        and s.target_table
        and s.target_table.split(".", 1)[-1] in cic_tables
        for s in steps
    ):
        return list(steps)
    return [s for s in steps if s.transactional] + [s for s in steps if not s.transactional]
