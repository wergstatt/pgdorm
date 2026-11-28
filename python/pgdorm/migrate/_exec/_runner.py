import asyncio
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    DdlAction,
    DriftError,
    DriftReport,
    HazardLevel,
    HistoryDivergenceError,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationStatusEnum,
    MigrationStep,
    PythonAction,
    QueryAction,
    UnsafeMigrationError,
    canonicalize_snapshot_with_pg,
    introspect_schema,
    pooler_search_path,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._ledger import (
    acquire_running,
    complete_migration,
    fail_migration,
    latest_applied,
    list_applied,
    record_baseline,
    record_event,
    record_step,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import (
    Migration,
    MigrationOp,
    MigrationPlan,
    compile_plan,
    compute_checksum,
    detect_drift,
    diff_snapshots,
)
from pgdorm.model import Table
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


async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan:
    """Compile and execute typed `MigrationOp`s directly without writing to the ledger."""
    target_schema = schema or conn._search_path or "public"
    plan = compile_plan(ops, schema=target_schema, online=online)
    for step in plan.steps:
        await execute_step(conn, step)
    return plan


def _require_write_pool(pool: Pool) -> None:
    if not isinstance(pool, Pool):
        raise TypeError("Migration operations require a read-write `pgdorm.Pool`, not `ReadPool`")


def _resolve_schema(pool: Pool, schema: str | None) -> str:
    return schema or pool._search_path or "public"


def _type_tables(tables: Sequence[type[Table]]) -> tuple[type[Table], ...]:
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


def _enforce_hazards(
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
        lines = [f"Migration {plan.version!r} ({plan.name}) blocked by safety hazards:"]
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
        op_kind=step.op_kind,
        target_table=step.target_table,
        sql_text=step.sql,
        lock_mode=step.lock_mode,
        hazard_level=step.hazard_level,
        transactional=step.transactional,
        status=MigrationStatusEnum.FAILED,
        duration_ms=duration_ms,
        error_detail=detail,
    )
    await record_event(
        pool,
        migration_id=migration_id,
        event_type=MigrationEventTypeEnum.STEP_FAIL,
        step_index=idx,
        duration_ms=duration_ms,
        detail=detail,
    )


async def _run_tx_group(
    pool: Pool,
    *,
    target_schema: str,
    migration_id: int,
    group: list[tuple[int, MigrationStep]],
    lock_timeout: str,
    statement_timeout: str,
    lock_retries: int,
    lock_retry_delay: float,
) -> None:
    needs_retry = any(step.retry_on_lock_timeout for _, step in group)
    attempts = max(1, lock_retries) if needs_retry else 1

    for attempt in range(1, attempts + 1):  # pragma: no branch - returns or raises in loop
        t0 = time.monotonic()
        try:
            async with pool.transaction(
                local_settings={
                    "lock_timeout": lock_timeout,
                    "statement_timeout": statement_timeout,
                    **pooler_search_path(pool),
                }
            ) as tx:
                await tx.advisory_xact_lock(f"pgdorm_ddl:{target_schema}")
                for _, step in group:
                    await execute_step(tx, step)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            for idx, step in group:
                await record_step(
                    pool,
                    migration_id=migration_id,
                    step_index=idx,
                    op_kind=step.op_kind,
                    target_table=step.target_table,
                    sql_text=step.sql,
                    lock_mode=step.lock_mode,
                    hazard_level=step.hazard_level,
                    transactional=True,
                    status=MigrationStatusEnum.APPLIED,
                    duration_ms=elapsed_ms,
                )
                await record_event(
                    pool,
                    migration_id=migration_id,
                    event_type=MigrationEventTypeEnum.STEP_OK,
                    step_index=idx,
                    duration_ms=elapsed_ms,
                    detail=step.description,
                )
            return
        except PostgresError as exc:
            if exc.sqlstate == _LOCK_NOT_AVAILABLE_SQLSTATE:
                if attempt < attempts:
                    await asyncio.sleep(lock_retry_delay * attempt)
                    continue
                failed_idx, failed_step = group[0]
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                await _record_step_failure(
                    pool, migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
                )
                raise MigrationLockError(
                    f"Lock timeout ({lock_timeout}) exceeded after {attempts} attempt(s) "
                    f"running {failed_step.description!r}: {exc}"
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
            op_kind=step.op_kind,
            target_table=step.target_table,
            sql_text=step.sql,
            lock_mode=step.lock_mode,
            hazard_level=step.hazard_level,
            transactional=False,
            status=MigrationStatusEnum.APPLIED,
            duration_ms=elapsed_ms,
        )
        await record_event(
            pool,
            migration_id=migration_id,
            event_type=MigrationEventTypeEnum.STEP_OK,
            step_index=idx,
            duration_ms=elapsed_ms,
            detail=step.description,
        )
    except BaseException as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        await _record_step_failure(pool, migration_id, idx, step, elapsed_ms, str(exc))
        raise


async def _execute_plan(
    pool: Pool,
    plan: MigrationPlan,
    *,
    target_schema: str,
    tables: Sequence[type[Table]],
    mode: MigrationModeEnum,
    parent_version: str | None,
    allow_destructive: bool,
    allow_breaking: bool,
    lock_timeout: str,
    statement_timeout: str,
    lock_retries: int,
    lock_retry_delay: float,
    lease_seconds: int,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord:
    _enforce_hazards(plan, allow_destructive=allow_destructive, allow_breaking=allow_breaking)
    started = time.monotonic()
    migration_id = await acquire_running(
        pool,
        target_schema=target_schema,
        plan=plan,
        mode=mode,
        parent_version=parent_version,
        lease_seconds=lease_seconds,
    )
    await record_event(
        pool,
        migration_id=migration_id,
        event_type=MigrationEventTypeEnum.START,
        detail=f"Starting {mode.name.lower()} migration {plan.version} ({plan.name})",
    )
    try:
        for is_tx, group in _group_steps(plan.steps):
            if is_tx:
                await _run_tx_group(
                    pool,
                    target_schema=target_schema,
                    migration_id=migration_id,
                    group=group,
                    lock_timeout=lock_timeout,
                    statement_timeout=statement_timeout,
                    lock_retries=lock_retries,
                    lock_retry_delay=lock_retry_delay,
                )
            else:
                idx, step = group[0]
                await _run_non_tx_step(pool, migration_id=migration_id, idx=idx, step=step)
        live_after = await introspect_schema(
            pool,
            target_schema,
            ignore_tables=ignore_tables,
            type_tables=_type_tables(tables),
        )
        total_ms = int((time.monotonic() - started) * 1000)
        rec = await complete_migration(
            pool,
            migration_id=migration_id,
            snapshot=live_after,
            duration_ms=total_ms,
        )
        await record_event(
            pool,
            migration_id=migration_id,
            event_type=MigrationEventTypeEnum.COMPLETE,
            duration_ms=total_ms,
            detail=f"Completed {len(plan.steps)} step(s)",
        )
        return rec
    except BaseException as exc:
        total_ms = int((time.monotonic() - started) * 1000)
        await fail_migration(
            pool,
            migration_id=migration_id,
            duration_ms=total_ms,
            error_detail=str(exc),
        )
        raise


async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    tables: Sequence[type[Table]] = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport:
    """Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    live = await introspect_schema(
        pool,
        target_schema,
        ignore_tables=ignore_tables,
        type_tables=_type_tables(tables),
    )
    latest = await latest_applied(pool, target_schema=target_schema)
    if latest is None:
        return DriftReport(
            schema=target_schema,
            items=(),
            invalid_indexes=live.invalid_indexes,
            unvalidated_constraints=live.unvalidated_constraints,
        )
    _, recorded = latest
    return detect_drift(recorded, live)


async def plan_migration(
    pool: Pool,
    tables: Sequence[type[Table]],
    *,
    schema: str | None = None,
    name: str = "sync",
    version: str | None = None,
    online: bool = True,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationPlan:
    """Dry-run diff of `tables` against live `pg_catalog` and compile PG 18 online steps."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    live = await introspect_schema(
        pool,
        target_schema,
        ignore_tables=ignore_tables,
        type_tables=_type_tables(tables),
    )
    raw_desired = snapshot_from_tables(*tables, schema=target_schema)
    canon_desired = await canonicalize_snapshot_with_pg(pool, raw_desired)
    ops = diff_snapshots(live, raw_desired, canonical_desired=canon_desired)
    ver = version or datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
    return compile_plan(
        ops,
        schema=target_schema,
        version=ver,
        name=name,
        online=online,
        target_snapshot=canon_desired,
    )


async def sync_schema(
    pool: Pool,
    tables: Sequence[type[Table]],
    *,
    schema: str | None = None,
    name: str = "sync",
    version: str | None = None,
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    allow_drift: bool = False,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord | None:
    """Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration` record."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    if not allow_drift:
        report = await check_drift(
            pool, schema=target_schema, tables=tables, ignore_tables=ignore_tables
        )
        if report.items:
            raise DriftError(
                f"Out-of-band schema drift detected in {target_schema!r} "
                f"({len(report.items)} difference(s)); inspect check_drift() or pass "
                "allow_drift=True.",
                report=report,
            )
    plan = await plan_migration(
        pool,
        tables,
        schema=target_schema,
        name=name,
        version=version,
        online=online,
        ignore_tables=ignore_tables,
    )
    if plan.is_empty:
        return None
    latest = await latest_applied(pool, target_schema=target_schema)
    parent_version = latest[0].version if latest is not None else None
    return await _execute_plan(
        pool,
        plan,
        target_schema=target_schema,
        tables=tables,
        mode=MigrationModeEnum.SYNC,
        parent_version=parent_version,
        allow_destructive=allow_destructive,
        allow_breaking=allow_breaking,
        lock_timeout=lock_timeout,
        statement_timeout=statement_timeout,
        lock_retries=lock_retries,
        lock_retry_delay=lock_retry_delay,
        lease_seconds=lease_seconds,
        ignore_tables=ignore_tables,
    )


async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    tables: Sequence[type[Table]] = (),
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    verify_checksums: bool = True,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> list[MigrationRecord]:
    """Mode B: apply ordered `pg.Migration` values with checksum & baseline verification."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    applied = await list_applied(pool, target_schema=target_schema)
    applied_versioned = [
        rec for rec in applied if rec.migration_mode_id is MigrationModeEnum.VERSIONED
    ]
    baseline_rec = next(
        (rec for rec in reversed(applied) if rec.migration_mode_id is MigrationModeEnum.BASELINE),
        None,
    )

    for m in migrations:
        if not m.version:
            raise ValueError(f"Migration {m.name!r} must declare a non-empty `version`")

    local_by_version = {m.version: m for m in migrations}
    for rec in applied_versioned:
        if rec.version not in local_by_version:
            raise HistoryDivergenceError(
                f"Applied migration {rec.version!r} ({rec.name}) is missing from local "
                "migrations list."
            )
        local = local_by_version[rec.version]
        expected_sum = compute_checksum(local.version, local.name, local.ops)
        if verify_checksums and expected_sum != rec.checksum:
            raise ChecksumMismatchError(
                f"Checksum mismatch for applied migration {local.version!r} ({local.name}): "
                f"DB has {rec.checksum[:12]}..., local has {expected_sum[:12]}..."
            )

    applied_versions = {rec.version for rec in applied}
    start_idx = 0
    if baseline_rec is not None:
        for idx, m in enumerate(migrations):
            if m.version <= baseline_rec.version:
                start_idx = idx + 1

    pending = [m for m in migrations[start_idx:] if m.version not in applied_versions]
    results: list[MigrationRecord] = []
    latest = await latest_applied(pool, target_schema=target_schema)
    parent_version = latest[0].version if latest is not None else None

    for m in pending:
        plan = compile_plan(
            m.ops,
            schema=target_schema,
            version=m.version,
            name=m.name,
            online=online,
        )
        rec = await _execute_plan(
            pool,
            plan,
            target_schema=target_schema,
            tables=tables,
            mode=MigrationModeEnum.VERSIONED,
            parent_version=parent_version,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            lock_timeout=lock_timeout,
            statement_timeout=statement_timeout,
            lock_retries=lock_retries,
            lock_retry_delay=lock_retry_delay,
            lease_seconds=lease_seconds,
            ignore_tables=ignore_tables,
        )
        results.append(rec)
        parent_version = rec.version
    return results


async def baseline_schema(
    pool: Pool,
    tables: Sequence[type[Table]] = (),
    *,
    schema: str | None = None,
    version: str = "0000_baseline",
    name: str = "baseline",
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord:
    """Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`."""
    _require_write_pool(pool)
    target_schema = _resolve_schema(pool, schema)
    existing = await list_applied(pool, target_schema=target_schema)
    if existing:
        raise HistoryDivergenceError(
            f"Cannot baseline schema {target_schema!r}: already has {len(existing)} applied "
            "migration(s)."
        )
    live = await introspect_schema(
        pool,
        target_schema,
        ignore_tables=ignore_tables,
        type_tables=_type_tables(tables),
    )
    checksum = compute_checksum(version, name, ())
    return await record_baseline(
        pool,
        target_schema=target_schema,
        version=version,
        name=name,
        checksum=checksum,
        snapshot=live,
    )
