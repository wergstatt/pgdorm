"""Migration runners (`sync_schema`, `baseline_schema`) and compiled-plan executor."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DdlAction,
    DriftError,
    MigrationPlan,
    MigrationStep,
    NamedProto,
    PythonAction,
    introspect_schemas,
)
from pgdorm.migrate._exec._backfill import ACTIVE_MIGRATION_LEASE
from pgdorm.migrate._exec._batch import (
    _group_steps,
    _hoist_transactional_before_cic,
    execute_step,
)
from pgdorm.migrate._exec._constraint_guard import (
    maybe_cleanup_failed_validation,
    run_group_prechecks,
    track_added_constraints,
)
from pgdorm.migrate._exec._hash_mismatch import build_hash_mismatch_error
from pgdorm.migrate._exec._ledger import (
    LeaseOptions,
    MigrationLease,
    default_runner_id,
)
from pgdorm.migrate._exec._ledger_models import MigrationRecord
from pgdorm.migrate._exec._ledger_queries import record_step_event
from pgdorm.migrate._exec._non_tx import exec_non_tx_ddl_step
from pgdorm.migrate._exec._policy import (
    LockPolicy,
    MigrationPolicy,
    MigrationTablesArg,
    PlanRunContext,
    StepKey,
    StepRecordEvent,
    enforce_policy,
    infer_target_schema,
    read_only_ignore_tables,
)
from pgdorm.migrate._exec._tx_batch import (
    AfterHashCheck,
    LeaseHeartbeat,
    _require_rw_pool,
    run_tx_step_group,
)
from pgdorm.migrate._exec._verify import (
    _plan_migration_core,
    _unpack_tables_arg,
    check_drift,
)
from pgdorm.migrate.enums import MigrationEventTypeEnum, MigrationModeEnum, MigrationStatusEnum
from pgdorm.runtime import Pool, PostgresError

_LOG = logging.getLogger(__name__)
_LEASE_RELEASE_TIMEOUT_SECONDS = 5.0


def _error_summary(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


async def _await_bounded(coro: Awaitable[object], limit_seconds: float) -> None:
    try:
        async with asyncio.timeout(limit_seconds):
            await coro
    except (TimeoutError, PostgresError, OSError, RuntimeError) as exc:
        _LOG.warning("Migration failure cleanup did not complete: %s", exc)


async def _run_cleanup_bounded(coro: Awaitable[object]) -> None:
    task = asyncio.create_task(_await_bounded(coro, _LEASE_RELEASE_TIMEOUT_SECONDS))
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue


async def _exec_non_tx_step(
    pool: Pool,
    lease: MigrationLease,
    step_idx: int,
    step: MigrationStep,
    *,
    lock_policy: LockPolicy,
    known_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    t0 = time.monotonic()

    async def _log(err: BaseException | None) -> None:
        st = MigrationStatusEnum.FAILED if err is not None else MigrationStatusEnum.APPLIED
        ev = MigrationEventTypeEnum.STEP_FAIL if err is not None else MigrationEventTypeEnum.STEP_OK
        await record_step_event(
            pool,
            StepRecordEvent(
                migration_record_id=lease.rec_id,
                step_index=step_idx,
                step=step,
                status=st,
                duration_ms=int((time.monotonic() - t0) * 1000),
                event_type=ev,
                error_detail=_error_summary(err) if err is not None else None,
            ),
        )

    try:
        if isinstance(step.action, DdlAction):
            await exec_non_tx_ddl_step(
                pool, lease, step, lock_policy=lock_policy, known_indexes=known_indexes
            )
        else:
            await execute_step(pool, step, known_invalid_indexes=known_indexes)
    except BaseException as exc:
        await _run_cleanup_bounded(_log(exc))
        raise
    await _log(None)


def _match_applied_step_key(
    step: MigrationStep,
    already_applied: Mapping[StepKey, int],
    seen_steps: Mapping[StepKey, int],
) -> StepKey | None:
    key = StepKey.from_step(step)
    if seen_steps.get(key, 0) < already_applied.get(key, 0):
        return key
    if isinstance(step.action, PythonAction):
        legacy_key = StepKey(
            op_kind=step.op_kind,
            target_table=step.target_table,
            sql_text=None,
            transactional=step.transactional,
        )
        if seen_steps.get(legacy_key, 0) < already_applied.get(legacy_key, 0):
            return legacy_key
    return None


async def _filter_pending_steps(
    pool: Pool,
    rec_id: int,
    group_steps: Sequence[tuple[int, MigrationStep]],
    already_applied: Mapping[StepKey, int],
    seen_steps: dict[StepKey, int],
    *,
    added_constraints: dict[tuple[str, str, str], MigrationStep] | None = None,
) -> list[tuple[int, MigrationStep]]:
    pending: list[tuple[int, MigrationStep]] = []
    for idx, step in group_steps:
        matched = _match_applied_step_key(step, already_applied, seen_steps)
        if matched is not None:
            seen_steps[matched] = seen_steps.get(matched, 0) + 1
            if added_constraints is not None and step.adds_constraint is not None:
                added_constraints[step.adds_constraint] = step
            await record_step_event(
                pool,
                StepRecordEvent(
                    migration_record_id=rec_id,
                    step_index=idx,
                    step=step,
                    status=MigrationStatusEnum.APPLIED,
                    duration_ms=0,
                    event_type=MigrationEventTypeEnum.STEP_SKIP,
                ),
            )
        else:
            pending.append((idx, step))
    return pending


async def _finalize_after_hash(
    pool: Pool,
    plan: MigrationPlan,
    *,
    verified_after_hash: str | None,
    ignore_tables: frozenset[str],
    ctx: PlanRunContext,
) -> tuple[str | None, DriftError | None, str | None]:
    if verified_after_hash is not None or not ctx.after_hash_schemas:
        return verified_after_hash, None, None
    live_after = await introspect_schemas(
        pool,
        ctx.after_hash_schemas,
        primary_schema=plan.schema,
        ignore_tables=ignore_tables,
        tracked_roles=ctx.tracked_roles,
    )
    actual_h = live_after.canonical_hash()
    if ctx.expected_after_hash is not None and ctx.expected_after_hash != actual_h:
        if ctx.accept_schema:
            note = (
                f"Accepted live schema hash {actual_h[:12]} "
                f"(expected {ctx.expected_after_hash[:12]})"
            )
            return actual_h, None, note
        drift_err = await build_hash_mismatch_error(
            pool,
            phase="after",
            schema=plan.schema,
            version=plan.version,
            expected_hash=ctx.expected_after_hash,
            live_snap=live_after,
            expected_migrations=ctx.expected_migrations,
            applied=True,
        )
        return actual_h, drift_err, None
    return actual_h, None, None


def _build_after_hash_check(
    plan: MigrationPlan,
    ctx: PlanRunContext,
    ignore_tables: frozenset[str],
    *,
    single_atomic_tx: bool,
) -> AfterHashCheck | None:
    if not (
        single_atomic_tx
        and not ctx.accept_schema
        and not ctx.already_applied_steps
        and ctx.expected_after_hash is not None
        and ctx.after_hash_schemas
    ):
        return None
    return AfterHashCheck(
        schema=plan.schema,
        version=plan.version,
        schemas=ctx.after_hash_schemas,
        expected_hash=ctx.expected_after_hash,
        ignore_tables=ignore_tables,
        tracked_roles=ctx.tracked_roles,
        expected_migrations=ctx.expected_migrations,
    )


def _format_orphaned_steps(
    already_applied: Mapping[StepKey, int],
    seen_steps: Mapping[StepKey, int],
) -> str | None:
    orphaned: list[str] = []
    for key, count in already_applied.items():
        missing = count - seen_steps.get(key, 0)
        if missing > 0:
            target = f" ({key.target_table})" if key.target_table else ""
            sql_hint = f": {key.sql_text}" if key.sql_text else ""
            orphaned.extend([f"{key.op_kind}{target}{sql_hint}"] * missing)
    if not orphaned:
        return None
    msg = (
        "Previously completed step(s) from a failed attempt are no longer in the "
        f"migration and remain in the database: {'; '.join(orphaned)}"
    )
    _LOG.warning("%s", msg)
    return msg


async def _run_tx_group_guarded(
    pool: Pool,
    plan: MigrationPlan,
    rec_id: int,
    pending: Sequence[tuple[int, MigrationStep]],
    *,
    lock_policy: LockPolicy,
    managed_schemas: tuple[str, ...],
    after_check: AfterHashCheck | None,
    added_constraints: dict[tuple[str, str, str], MigrationStep],
) -> str | None:
    if not plan.atomic:
        await run_group_prechecks(pool, plan, rec_id, pending)
    try:
        chk_h = await run_tx_step_group(
            pool,
            rec_id,
            pending,
            lock_policy=lock_policy,
            managed_schemas=managed_schemas,
            after_check=after_check,
        )
    except PostgresError as exc:
        await maybe_cleanup_failed_validation(
            pool,
            plan,
            rec_id,
            pending,
            exc,
            added_constraints=added_constraints,
            lock_policy=lock_policy,
        )
        raise
    track_added_constraints(pending, added_constraints)
    return chk_h


async def _execute_step_groups(
    pool: Pool,
    plan: MigrationPlan,
    groups: Sequence[tuple[bool, list[tuple[int, MigrationStep]]]],
    *,
    lease: MigrationLease,
    hb: LeaseHeartbeat,
    policy: MigrationPolicy,
    eff_managed: tuple[str, ...],
    ctx: PlanRunContext,
) -> tuple[str | None, str | None]:
    verified_after_hash: str | None = plan.after_snapshot_hash
    known_indexes = None if ctx.already_applied_steps else ctx.known_live_indexes
    seen_steps: dict[StepKey, int] = {}
    added_constraints: dict[tuple[str, str, str], MigrationStep] = {}
    single_atomic_tx = len(groups) == 1 and groups[0][0]
    for is_tx, group_steps in groups:
        hb.check_alive()
        pending = await _filter_pending_steps(
            pool,
            lease.rec_id,
            group_steps,
            ctx.already_applied_steps,
            seen_steps,
            added_constraints=added_constraints,
        )
        if not pending:
            continue
        after_chk = _build_after_hash_check(
            plan, ctx, policy.ignore_tables, single_atomic_tx=single_atomic_tx
        )
        if is_tx:
            chk_h = await _run_tx_group_guarded(
                pool,
                plan,
                lease.rec_id,
                pending,
                lock_policy=policy.lock_policy,
                managed_schemas=eff_managed,
                after_check=after_chk,
                added_constraints=added_constraints,
            )
            if chk_h is not None:
                verified_after_hash = chk_h
        else:
            for idx, step in pending:
                hb.check_alive()
                await _exec_non_tx_step(
                    pool,
                    lease,
                    idx,
                    step,
                    lock_policy=policy.lock_policy,
                    known_indexes=known_indexes,
                )
    hb.check_alive()
    return verified_after_hash, _format_orphaned_steps(ctx.already_applied_steps, seen_steps)


async def _run_compiled_plan(
    pool: Pool,
    plan: MigrationPlan,
    *,
    mode: MigrationModeEnum,
    policy: MigrationPolicy,
    ctx: PlanRunContext | None = None,
) -> MigrationRecord:
    run_ctx = ctx or PlanRunContext()
    enforce_policy(plan, policy)
    eff_managed = run_ctx.managed_schemas or plan.schemas or (plan.schema,)
    owner = default_runner_id()
    t_start = time.monotonic()
    lease = await MigrationLease.acquire(
        pool,
        plan,
        mode=mode,
        parent_version=run_ctx.parent_version,
        lease=LeaseOptions(
            lease_seconds=policy.lock_policy.lease_seconds,
            managed_schemas=eff_managed,
            managed_roles=run_ctx.managed_roles,
            locked_by=owner,
        ),
    )
    exec_steps = list(plan.steps) if plan.atomic else _hoist_transactional_before_cic(plan.steps)
    groups = _group_steps(exec_steps, atomic=plan.atomic)
    token = ACTIVE_MIGRATION_LEASE.set(lease)
    try:
        async with LeaseHeartbeat(pool, lease) as hb:
            verified_after_hash, orphaned_detail = await _execute_step_groups(
                pool,
                plan,
                groups,
                lease=lease,
                hb=hb,
                policy=policy,
                eff_managed=eff_managed,
                ctx=run_ctx,
            )
            after_hash, post_drift_err, accept_note = await _finalize_after_hash(
                pool,
                plan,
                verified_after_hash=verified_after_hash,
                ignore_tables=policy.ignore_tables,
                ctx=run_ctx,
            )
    except BaseException as exc:
        dur_ms = int((time.monotonic() - t_start) * 1000)
        await _run_cleanup_bounded(
            lease.release(pool, error_detail=_error_summary(exc), duration_ms=dur_ms)
        )
        raise
    finally:
        ACTIVE_MIGRATION_LEASE.reset(token)

    dur_ms = int((time.monotonic() - t_start) * 1000)
    if post_drift_err is not None:
        await lease.release(
            pool,
            after_snapshot_hash=after_hash,
            duration_ms=dur_ms,
            snapshot_verified=False,
            error_detail=str(post_drift_err),
        )
        raise post_drift_err
    done_detail = accept_note or orphaned_detail
    done = await lease.release(
        pool, after_snapshot_hash=after_hash, duration_ms=dur_ms, detail=done_detail
    )
    assert done is not None
    return done


async def _check_sync_drift(
    pool: Pool,
    tables: MigrationTablesArg,
    plan: MigrationPlan,
    pol: MigrationPolicy,
    *,
    latest: MigrationRecord | None,
    failed_rec: MigrationRecord | None,
) -> str | None:
    parent_ver = latest.version if latest is not None else None
    if pol.allow_drift:
        return parent_ver
    has_ver_fail = failed_rec is not None and failed_rec.migration_mode_type_id == int(
        MigrationModeEnum.VERSIONED
    )
    hash_drifted = (
        latest is not None
        and latest.after_snapshot_hash is not None
        and plan.before_snapshot_hash is not None
        and latest.after_snapshot_hash != plan.before_snapshot_hash
    )
    if not (has_ver_fail or hash_drifted):
        return parent_ver
    resumable = (
        not has_ver_fail
        and latest is not None
        and failed_rec is not None
        and failed_rec.migration_mode_type_id == int(MigrationModeEnum.SYNC)
        and failed_rec.before_snapshot_hash == latest.after_snapshot_hash
    )
    if resumable:
        return parent_ver
    report = await check_drift(
        pool,
        tables=tables,
        schema=plan.schema,
        schemas=pol.schemas or None,
        ignore_tables=pol.ignore_tables,
    )
    extra = (
        f" (after failed versioned migration '{failed_rec.slug}': {failed_rec.error_detail})"
        if has_ver_fail and failed_rec is not None
        else ""
    )
    base_h = latest.after_snapshot_hash[:12] if latest and latest.after_snapshot_hash else "none"
    raise DriftError(
        f"Live schema '{plan.schema}' drifted from recorded hash {base_h}{extra}",
        report=report,
    )


def _with_ro_ignore_tables(
    pol: MigrationPolicy,
    tables: Sequence[type],
    schema_hint: str | None,
) -> MigrationPolicy:
    prim_hint = infer_target_schema(schema_hint, tables, schemas=pol.schemas)
    ro_ignore = read_only_ignore_tables(tables, primary_schema=prim_hint.split(",", 1)[0].strip())
    return replace(pol, ignore_tables=pol.ignore_tables | ro_ignore) if ro_ignore else pol


async def sync_schema(
    pool: Pool,
    tables: MigrationTablesArg,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "sync",
    policy: MigrationPolicy | None = None,
) -> MigrationRecord | None:
    """Declaratively diff live DB against `tables` and execute the resulting plan."""
    _require_rw_pool(pool)
    pol = policy or MigrationPolicy()
    if schemas is not None:
        pol = replace(pol, schemas=tuple(schemas))
    t_tbls, t_roles, _, _ = _unpack_tables_arg(tables)
    pol = _with_ro_ignore_tables(pol, t_tbls, schema or pool.search_path)
    plan, live_snap, latest, failed_rec = await _plan_migration_core(
        pool, tables, schema=schema, title=title, policy=pol, for_sync=True
    )
    tracked = frozenset(r.name if isinstance(r, NamedProto) else str(r) for r in t_roles)
    managed_roles = tuple(sorted(tracked))
    if plan.is_empty:
        if (
            failed_rec is not None
            and failed_rec.migration_mode_type_id == int(MigrationModeEnum.SYNC)
            and (latest is None or latest.after_snapshot_hash != plan.before_snapshot_hash)
        ):
            managed = plan.schemas or (plan.schema,)
            lease = await MigrationLease.acquire(
                pool,
                plan,
                mode=MigrationModeEnum.SYNC,
                parent_version=latest.version if latest is not None else None,
                lease=LeaseOptions(
                    lease_seconds=pol.lock_policy.lease_seconds,
                    managed_schemas=managed,
                    managed_roles=managed_roles,
                ),
            )
            return await lease.release(pool, after_snapshot_hash=plan.before_snapshot_hash)
        return None
    parent_ver = await _check_sync_drift(
        pool, tables, plan, pol, latest=latest, failed_rec=failed_rec
    )
    managed = plan.schemas or (plan.schema,)
    live_idxs = frozenset(
        (tbl.schema or live_snap.schema, ix.name)
        for tbl in live_snap.tables.values()
        for ix in tbl.indexes
    )
    return await _run_compiled_plan(
        pool,
        replace(plan, after_snapshot_hash=None),
        mode=MigrationModeEnum.SYNC,
        policy=pol,
        ctx=PlanRunContext(
            parent_version=parent_ver,
            after_hash_schemas=managed,
            tracked_roles=tracked,
            managed_roles=managed_roles,
            managed_schemas=managed,
            known_live_indexes=live_idxs,
        ),
    )
