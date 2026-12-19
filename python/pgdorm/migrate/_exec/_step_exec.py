"""Step grouping, hazard enforcement, and transactional/non-transactional execution."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import assert_never
from typing import cast as typing_cast

from pgdorm._pgdorm import PostgresError, RustCompiledDdl
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    LockPolicy,
    MigrationError,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PgClass,
    PgIndex,
    PgNamespace,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    UnsafeMigrationError,
    pooler_search_path,
)
from pgdorm.migrate._exec._batch import (
    SKIPPED_NN_CONSTRAINTS,
    ManagedScope,
    MigrationPolicy,
    group_ledger_rows,
    introspect_for_tables,
    parse_add_nn_nv,
    parse_validate_con,
    run_idempotent_not_null,
    run_steps_committed,
)
from pgdorm.migrate._exec._ledger import (
    ACTIVE_LEASE,
    acquire_running,
    complete_migration,
    fail_migration,
    record_step,
    record_step_with_lease,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.query import select
from pgdorm.runtime import Pool, Transaction

_LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"
_DUPLICATE_OBJECT_SQLSTATE = "42710"
_DEFAULT_POLICY = MigrationPolicy()


__all__ = [
    "SKIPPED_NN_CONSTRAINTS",
    "enforce_hazards",
    "execute_plan",
    "execute_step",
]


async def _drop_invalid_concurrent_index(
    conn: Pool | Transaction,
    schema: str,
    index_name: str,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Drop a leftover `INVALID` index before `CREATE INDEX CONCURRENTLY IF NOT EXISTS`."""
    if known_invalid_indexes is not None and (schema, index_name) not in known_invalid_indexes:
        return
    row = await conn.one_or_none(
        select(PgIndex)
        .columns(PgIndex.indisvalid)
        .join(PgClass, via=PgIndex.indexrelid)
        .join(PgNamespace)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == index_name))
    )
    if row is not None and not row[0]:
        await conn._execute_ddl(RustCompiledDdl.drop_index(schema, index_name, concurrently=True))


async def _execute_ddl_step(
    conn: Pool | Transaction,
    step: MigrationStep,
    action: DdlAction,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    if action.concurrent_index is not None:
        await _drop_invalid_concurrent_index(
            conn, *action.concurrent_index, known_invalid_indexes=known_invalid_indexes
        )
    skipped = SKIPPED_NN_CONSTRAINTS.get()
    if (
        skipped
        and step.op_kind == "validate_constraint"
        and (parsed_val := parse_validate_con(action.ddl.sql)) is not None
        and parsed_val in skipped
    ):
        return
    if step.op_kind == "create_role":
        try:
            if isinstance(conn, Transaction):
                async with conn.savepoint():
                    await conn._execute_ddl(action.ddl)
            else:
                await conn._execute_ddl(action.ddl)
        except PostgresError as exc:
            if exc.sqlstate != _DUPLICATE_OBJECT_SQLSTATE:
                raise
        return
    if step.op_kind == "set_not_null" and (parsed := parse_add_nn_nv(action.ddl.sql)) is not None:
        await run_idempotent_not_null(conn, action.ddl, parsed)
        return
    await conn._execute_ddl(action.ddl)


async def execute_step(
    conn: Pool | Transaction,
    step: MigrationStep,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python)."""
    match step.action:
        case DdlAction() as action:
            await _execute_ddl_step(conn, step, action, known_invalid_indexes=known_invalid_indexes)
        case QueryAction(query=q):
            await conn._execute_compiled(q)
        case PythonAction(fn=fn, atomic=atomic):
            if not atomic:
                if not isinstance(conn, Pool):
                    raise MigrationError(
                        "RunPython(atomic=False) requires a Pool and cannot run inside Transaction"
                    )
                # typing-boundary: atomic=False dispatches Pool to PythonMigrationFn
                pool_fn = typing_cast(Callable[[Pool], Awaitable[None]], fn)
                await pool_fn(conn)
                return
            # typing-boundary: atomic=True dispatches Transaction to PythonMigrationFn
            tx_fn = typing_cast(Callable[[Transaction], Awaitable[None]], fn)
            if isinstance(conn, Transaction):
                await tx_fn(conn)
            else:
                async with conn.transaction() as tx:
                    await tx_fn(tx)
        case _:
            assert_never(step.action)


type _StepGroup = tuple[bool, list[tuple[int, MigrationStep]]]


def _flush_segment(
    groups: list[_StepGroup],
    seg_tx: list[tuple[int, MigrationStep]],
    seg_post: list[_StepGroup],
) -> None:
    if seg_tx:
        groups.append((True, list(seg_tx)))
        seg_tx.clear()
    if seg_post:
        groups.extend(seg_post)
        seg_post.clear()


_STRUCTURAL_BARRIERS = frozenset(
    {
        "drop_table",
        "drop_column",
        "rename_table",
        "rename_column",
        "alter_column_type",
        "drop_schema",
    }
)
_POST_UNIQUE_BARRIERS = (
    frozenset({"add_foreign_key", "rename_constraint", "drop_constraint"}) | _STRUCTURAL_BARRIERS
)
_POST_CREATE_INDEX_BARRIERS = frozenset({"rename_index"}) | _STRUCTURAL_BARRIERS
_POST_VALIDATE_BARRIERS = (
    frozenset({"drop_constraint", "rename_constraint", "alter_constraint_enforced"})
    | _STRUCTURAL_BARRIERS
)


def _needs_post_flush(post_kinds: set[str], op_kind: str) -> bool:
    if "drop_index" in post_kinds:
        return True
    if "add_unique" in post_kinds and op_kind in _POST_UNIQUE_BARRIERS:
        return True
    if "create_index" in post_kinds and op_kind in _POST_CREATE_INDEX_BARRIERS:
        return True
    return "validate_constraint" in post_kinds and op_kind in _POST_VALIDATE_BARRIERS


def _group_steps(steps: tuple[MigrationStep, ...]) -> list[_StepGroup]:
    """Batch transactional DDL before post steps, flushing before Python/dependency barriers."""
    groups: list[_StepGroup] = []
    seg_tx: list[tuple[int, MigrationStep]] = []
    seg_post: list[_StepGroup] = []
    post_kinds: set[str] = set()
    for idx, step in enumerate(steps):
        if isinstance(step.action, PythonAction):
            _flush_segment(groups, seg_tx, seg_post)
            post_kinds.clear()
            groups.append((step.action.atomic, [(idx, step)]))
        elif not step.transactional or step.separate_tx:
            seg_post.append((step.transactional, [(idx, step)]))
            post_kinds.add(step.op_kind)
        else:
            if post_kinds and _needs_post_flush(post_kinds, step.op_kind):
                _flush_segment(groups, seg_tx, seg_post)
                post_kinds.clear()
            seg_tx.append((idx, step))
    _flush_segment(groups, seg_tx, seg_post)
    return groups


def enforce_hazards(plan: MigrationPlan, *, allow_destructive: bool, allow_breaking: bool) -> None:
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
    migration_record_id: int,
    idx: int,
    step: MigrationStep,
    duration_ms: int,
    detail: str,
) -> None:
    await record_step(
        pool,
        migration_record_id=migration_record_id,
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
    lock_schemas: Sequence[str],
    migration_record_id: int,
    group: list[tuple[int, MigrationStep]],
    lock_policy: LockPolicy,
    pre_commit: Callable[[Transaction], Awaitable[None]] | None = None,
) -> None:
    attempts = max(1, lock_policy.lock_retries)

    for attempt in range(1, attempts + 1):  # pragma: no branch - returns or raises in loop
        t0 = time.monotonic()
        failed_step_ref = [group[0]]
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
                    group,
                    target_schema=target_schema,
                    lock_schemas=lock_schemas,
                    ledger=group_ledger_rows(migration_record_id, group),
                    pre_commit=pre_commit,
                    failed_step_ref=failed_step_ref,
                )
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
                migration_record_id,
                failed_idx,
                failed_step,
                int((time.monotonic() - t0) * 1000),
                str(exc),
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
        await execute_step(pool, step, known_invalid_indexes=known_invalid_indexes)
        await record_step_with_lease(
            pool,
            migration_record_id=migration_record_id,
            step_index=idx,
            step=step,
            duration_ms=int((time.monotonic() - t0) * 1000),
            lease_seconds=lease_seconds,
        )
    except BaseException as exc:
        await _record_step_failure(
            pool, migration_record_id, idx, step, int((time.monotonic() - t0) * 1000), str(exc)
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
    groups: Sequence[_StepGroup],
    *,
    scope: ManagedScope,
    migration_record_id: int,
    lock_policy: LockPolicy,
    already_applied_steps: frozenset[int],
    pre_commit: Callable[[Transaction], Awaitable[None]] | None,
) -> None:
    lock_schemas = tuple(scope.schemas) if scope.schemas else ()
    for is_tx, group in groups:
        if all(idx in already_applied_steps for idx, _ in group):
            await _record_skipped_group(pool, migration_record_id=migration_record_id, group=group)
            continue
        if is_tx:
            await _run_tx_group(
                pool,
                target_schema=scope.target_schema,
                lock_schemas=lock_schemas,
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
                known_invalid_indexes=scope.known_invalid_indexes,
            )


async def execute_plan(
    pool: Pool,
    plan: MigrationPlan,
    *,
    scope: ManagedScope,
    mode: MigrationModeEnum,
    parent_version: str | None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
    verify_after: Callable[[SchemaSnapshot], None] | None = None,
    already_applied_steps: frozenset[int] = frozenset(),
) -> tuple[MigrationRecord, SchemaSnapshot]:
    enforce_hazards(
        plan, allow_destructive=policy.allow_destructive, allow_breaking=policy.allow_breaking
    )
    lock_policy = policy.lock_policy
    started = time.monotonic()
    migration_record_id = await acquire_running(
        pool,
        target_schema=scope.target_schema,
        plan=plan,
        mode=mode,
        parent_version=parent_version,
        start_detail=f"Starting {mode.name.lower()} migration {plan.slug} ({plan.title})",
        lease_seconds=lock_policy.lease_seconds,
    )
    live_after: SchemaSnapshot | None = None
    try:
        groups = _group_steps(plan.steps)
        remaining = [
            (is_tx, grp)
            for is_tx, grp in groups
            if not all(idx in already_applied_steps for idx, _ in grp)
        ]
        verify_in_tx = verify_after is not None and len(remaining) == 1 and remaining[0][0]

        async def _verify_pre_commit(tx: Transaction) -> None:
            nonlocal live_after
            assert verify_after is not None
            live_after = await introspect_for_tables(
                tx,
                scope.target_schema,
                scope.tables,
                scope.ignore_tables,
                scope.type_tables,
                schemas=scope.schemas,
                roles=scope.role_names,
            )
            verify_after(live_after)

        token = SKIPPED_NN_CONSTRAINTS.set(set())
        try:
            await _run_plan_groups(
                pool,
                groups,
                scope=scope,
                migration_record_id=migration_record_id,
                lock_policy=lock_policy,
                already_applied_steps=already_applied_steps,
                pre_commit=_verify_pre_commit if verify_in_tx else None,
            )
        finally:
            SKIPPED_NN_CONSTRAINTS.reset(token)

        if live_after is None:
            live_after = await introspect_for_tables(
                pool,
                scope.target_schema,
                scope.tables,
                scope.ignore_tables,
                scope.type_tables,
                schemas=scope.schemas,
                roles=scope.role_names,
            )
            if verify_after is not None:
                verify_after(live_after)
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
