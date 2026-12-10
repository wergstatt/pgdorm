"""Ledger-backed migration rollback planning and atomic execution."""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    HistoryDivergenceError,
    IrreversibleMigrationError,
    LockPolicy,
    SchemaSnapshot,
)
from pgdorm.migrate._exec._batch import introspect_for_tables, type_tables
from pgdorm.migrate._exec._ledger import (
    abort_rollback,
    begin_rollback,
    complete_rollback,
    complete_rollback_in_tx,
    fail_migration,
    find_dirty_failed_migration,
    list_applied,
)
from pgdorm.migrate._exec._schema import MigrationModeType, MigrationRecord
from pgdorm.migrate._exec._step_exec import (
    _group_steps,
    _run_non_tx_step,
    _run_tx_group,
    enforce_hazards,
)
from pgdorm.migrate._exec._verify import (
    require_write_pool,
    resolve_managed_schemas,
    resolve_schema,
    verify_live_snapshot_hash,
)
from pgdorm.migrate._plan import (
    CreateExtension,
    CreateSchema,
    Migration,
    MigrationOp,
    MigrationPlan,
    compute_checksum,
    op_from_dict,
    reverse_migration,
)
from pgdorm.model import AnyTable, JsonValue
from pgdorm.runtime import Pool, Transaction

_DEFAULT_LOCK_POLICY = LockPolicy()

__all__ = [
    "RollbackOptions",
    "RollbackStepPlan",
    "plan_rollback",
    "rollback_schema",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class RollbackOptions:
    """Execution, lock, and verification options for `rollback_schema`."""

    schemas: Sequence[str] | None = None
    tables: Sequence[AnyTable] = ()
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    verify_checksums: bool = True
    verify_snapshot: bool = True
    ignore_tables: frozenset[str] = frozenset()


_DEFAULT_ROLLBACK_OPTIONS = RollbackOptions()


@dataclass(frozen=True, kw_only=True, slots=True)
class RollbackStepPlan:
    record: MigrationRecord
    plan: MigrationPlan
    target_before_snapshot: SchemaSnapshot
    expected_after_hash: str | None


def _validate_rollback_args(steps: int | None, to: str | None) -> tuple[int | None, str | None]:
    if steps is not None and to is not None:
        raise ValueError("Specify at most one of `steps` or `to`, not both.")
    if steps is None and to is None:
        return 1, None
    if steps is not None and steps < 1:
        raise ValueError("`steps` must be >= 1.")
    return steps, to


def _select_rollback_targets(
    applied: Sequence[MigrationRecord],
    *,
    steps: int | None,
    to: str | None,
    target_schema: str,
    local_by_version: Mapping[str, Migration],
) -> list[tuple[int, MigrationRecord]]:
    if to is not None:
        idx = next((i for i, r in enumerate(applied) if r.version == to), None)
        if idx is None:
            if to in local_by_version:
                latest_msg = (
                    f"latest applied is {applied[-1].version!r}"
                    if applied
                    else "no migrations are applied"
                )
                raise HistoryDivergenceError(
                    f"Target version {to!r} is not applied yet ({latest_msg}); "
                    "use `pgdorm migration upgrade` to apply newer migrations."
                )
            raise HistoryDivergenceError(
                f"Target version {to!r} is not in applied migrations for schema {target_schema!r}."
            )
        return [(pos, applied[pos]) for pos in range(len(applied) - 1, idx, -1)]
    assert steps is not None
    if not applied:
        return []
    if steps > len(applied):
        raise HistoryDivergenceError(
            f"Cannot roll back {steps} step(s): only {len(applied)} applied migration(s) exist."
        )
    start = len(applied) - steps
    return [(pos, applied[pos]) for pos in range(len(applied) - 1, start - 1, -1)]


def _resolve_ops_for_record(
    rec: MigrationRecord,
    local_by_version: Mapping[str, Migration],
    *,
    verify_checksums: bool,
) -> tuple[MigrationOp, ...]:
    if (local := local_by_version.get(rec.version)) is not None:
        if (
            verify_checksums
            and (expected := compute_checksum(local.version, local.ops)) != rec.checksum
        ):
            raise ChecksumMismatchError(
                f"Checksum mismatch for migration {local.version!r} ({local.title}): "
                f"DB has {str(rec.checksum)[:8]}..., local has {str(expected)[:8]}..."
            )
        return local.ops
    ops: list[MigrationOp] = []
    for raw_item in rec.ops_json:
        if isinstance(raw_item, Mapping) and raw_item.get("op") == "run_python":
            raise IrreversibleMigrationError(
                f"Migration {rec.slug!r} contains RunPython op {raw_item.get('name')!r}; "
                "pass `migrations=` with its Python Migration definition to roll back."
            )
        ops.append(_decode_ledger_op(raw_item))
    return tuple(ops)


def _decode_ledger_op(raw_item: JsonValue) -> MigrationOp:
    if not isinstance(raw_item, Mapping):
        raise IrreversibleMigrationError(
            f"Ledger ops_json entry is malformed: expected object, got {type(raw_item).__name__}."
        )
    return op_from_dict(raw_item)


def _expected_rollback_hash(
    *,
    pos: int,
    applied: Sequence[MigrationRecord],
    rec: MigrationRecord,
    ops: tuple[MigrationOp, ...],
    before_snapshot: SchemaSnapshot,
) -> str:
    added_exts = {op.name for op in ops if isinstance(op, CreateExtension)}
    if pos > 0:
        prev_rec = applied[pos - 1]
        if added_exts:
            with_exts = replace(
                before_snapshot,
                extensions=tuple(sorted(set(before_snapshot.extensions) | added_exts)),
            )
            return with_exts.canonical_hash()
        return prev_rec.after_snapshot_hash or before_snapshot.canonical_hash()
    if rec.before_snapshot_hash is not None and not added_exts:
        return rec.before_snapshot_hash
    with_exts = (
        replace(
            before_snapshot,
            extensions=tuple(sorted(set(before_snapshot.extensions) | added_exts)),
        )
        if added_exts
        else before_snapshot
    )
    return with_exts.canonical_hash()


def _build_rollback_step_plan(
    *,
    pos: int,
    rec: MigrationRecord,
    applied: Sequence[MigrationRecord],
    target_schema: str,
    local_by_version: Mapping[str, Migration],
    online: bool,
    verify_checksums: bool,
) -> RollbackStepPlan:
    if rec.migration_mode_type_id is MigrationModeType.BASELINE:
        raise IrreversibleMigrationError(
            f"Cannot roll back BASELINE migration {rec.slug!r}; "
            f"pass --to {rec.version} to stop at the baseline."
        )
    ops = _resolve_ops_for_record(rec, local_by_version, verify_checksums=verify_checksums)
    if pos > 0:
        before_snapshot = SchemaSnapshot.from_dict(applied[pos - 1].schema_snapshot)
    else:
        created_schemas = {op.schema for op in ops if isinstance(op, CreateSchema)}
        rec_schemas = SchemaSnapshot.from_dict(rec.schema_snapshot).schemas
        root_schemas = tuple(s for s in rec_schemas if s not in created_schemas)
        before_snapshot = SchemaSnapshot(
            schema=target_schema, schemas=root_schemas, tables=frozendict()
        )
    rev_plan = reverse_migration(
        Migration(version=rec.version, title=rec.title, ops=ops),
        before_snapshot,
        schema=target_schema,
        online=online,
    )
    expected_hash = _expected_rollback_hash(
        pos=pos,
        applied=applied,
        rec=rec,
        ops=ops,
        before_snapshot=before_snapshot,
    )
    return RollbackStepPlan(
        record=rec,
        plan=rev_plan,
        target_before_snapshot=before_snapshot,
        expected_after_hash=expected_hash,
    )


async def plan_rollback(
    pool: Pool,
    *,
    steps: int | None = None,
    to: str | None = None,
    schema: str | None = None,
    migrations: Sequence[Migration] = (),
    online: bool = True,
    verify_checksums: bool = True,
) -> list[RollbackStepPlan]:
    """Plan ledger-backed reverse migrations without acquiring locks or mutating PostgreSQL."""
    eff_steps, eff_to = _validate_rollback_args(steps, to)
    target_schema = resolve_schema(pool, schema)
    applied = await list_applied(pool, target_schema=target_schema)
    latest_id = applied[-1].migration_id if applied else 0
    if (
        dirty := await find_dirty_failed_migration(
            pool, target_schema=target_schema, latest_applied_id=latest_id
        )
    ) is not None:
        raise HistoryDivergenceError(
            f"Dirty failed migration {dirty.slug!r} (id={dirty.migration_id}) exists in schema "
            f"{target_schema!r}; inspect `pgdorm migration history` and `pgdorm drift` before "
            "rolling back."
        )
    local_by_version = {m.version: m for m in migrations}
    targets = _select_rollback_targets(
        applied,
        steps=eff_steps,
        to=eff_to,
        target_schema=target_schema,
        local_by_version=local_by_version,
    )
    return [
        _build_rollback_step_plan(
            pos=pos,
            rec=rec,
            applied=applied,
            target_schema=target_schema,
            local_by_version=local_by_version,
            online=online,
            verify_checksums=verify_checksums,
        )
        for pos, rec in targets
    ]


def _rollback_managed_schemas(
    target_schema: str, item: RollbackStepPlan, options: RollbackOptions
) -> tuple[str, ...]:
    if options.schemas or options.tables:
        return resolve_managed_schemas(
            target_schema, options.tables, options.schemas, pending_ops=item.plan.ops
        )
    rec_snap = SchemaSnapshot.from_dict(item.record.schema_snapshot)
    before_snap = item.target_before_snapshot
    found = {
        target_schema,
        *rec_snap.schemas,
        *before_snap.schemas,
        *(t.schema or target_schema for t in rec_snap.tables.values()),
        *(t.schema or target_schema for t in before_snap.tables.values()),
    }
    return tuple(sorted(found))


async def _run_multi_group_rollback(
    pool: Pool,
    *,
    target_schema: str,
    managed: tuple[str, ...],
    item: RollbackStepPlan,
    options: RollbackOptions,
    verify_after: Callable[[SchemaSnapshot], None] | None,
    started: float,
) -> tuple[MigrationRecord, int, bool]:
    rec = item.record
    groups = _group_steps(item.plan.steps)
    committed_groups = 0
    started_non_tx = False
    try:
        for is_tx, group in groups:
            if is_tx:
                await _run_tx_group(
                    pool,
                    target_schema=target_schema,
                    lock_schemas=managed,
                    migration_id=rec.migration_id,
                    group=group,
                    lock_policy=options.lock_policy,
                )
            else:
                started_non_tx = True
                idx, step = group[0]
                await _run_non_tx_step(pool, migration_id=rec.migration_id, idx=idx, step=step)
            committed_groups += 1
        if verify_after is not None:
            live_after = await introspect_for_tables(
                pool,
                target_schema,
                options.tables,
                options.ignore_tables,
                type_tables(options.tables),
                schemas=managed,
            )
            verify_after(live_after)
        done_rec = await complete_rollback(
            pool,
            migration_id=rec.migration_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            detail=f"Rolled back {rec.slug} ({len(item.plan.steps)} step(s))",
        )
    except BaseException as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        if committed_groups == 0 and not started_non_tx:
            await abort_rollback(
                pool, migration_id=rec.migration_id, duration_ms=elapsed, error_detail=str(exc)
            )
        else:
            await fail_migration(
                pool, migration_id=rec.migration_id, duration_ms=elapsed, error_detail=str(exc)
            )
        raise
    return done_rec, committed_groups, started_non_tx


async def _execute_rollback_item(
    pool: Pool,
    item: RollbackStepPlan,
    *,
    target_schema: str,
    options: RollbackOptions,
) -> MigrationRecord:
    rec = item.record
    managed = _rollback_managed_schemas(target_schema, item, options)
    verify_after: Callable[[SchemaSnapshot], None] | None = (
        (
            lambda snap, h=item.expected_after_hash, s=item.plan.slug: verify_live_snapshot_hash(
                snap, h, phase="after", slug=s
            )
        )
        if options.verify_snapshot and item.expected_after_hash is not None
        else None
    )
    started = time.monotonic()
    await begin_rollback(
        pool,
        target_schema=target_schema,
        migration_id=rec.migration_id,
        lease_seconds=options.lock_policy.lease_seconds,
    )
    groups = _group_steps(item.plan.steps)
    if len(groups) == 1 and groups[0][0]:
        try:
            return await _run_single_tx_rollback(
                pool,
                target_schema=target_schema,
                managed=managed,
                item=item,
                options=options,
                verify_after=verify_after,
                started=started,
            )
        except BaseException as exc:
            await abort_rollback(
                pool,
                migration_id=rec.migration_id,
                duration_ms=int((time.monotonic() - started) * 1000),
                error_detail=str(exc),
            )
            raise
    done_rec, _, _ = await _run_multi_group_rollback(
        pool,
        target_schema=target_schema,
        managed=managed,
        item=item,
        options=options,
        verify_after=verify_after,
        started=started,
    )
    return done_rec


async def _run_single_tx_rollback(
    pool: Pool,
    *,
    target_schema: str,
    managed: tuple[str, ...],
    item: RollbackStepPlan,
    options: RollbackOptions,
    verify_after: Callable[[SchemaSnapshot], None] | None,
    started: float,
) -> MigrationRecord:
    done_rec: MigrationRecord | None = None
    group = _group_steps(item.plan.steps)[0][1]
    tts = type_tables(options.tables)
    detail = f"Rolled back {item.record.slug} ({len(item.plan.steps)} step(s))"

    async def _pre_commit_and_complete(tx: Transaction) -> None:
        nonlocal done_rec
        if verify_after is not None:
            live_after = await introspect_for_tables(
                tx, target_schema, options.tables, options.ignore_tables, tts, schemas=managed
            )
            verify_after(live_after)
        done_rec = await complete_rollback_in_tx(
            tx,
            migration_id=item.record.migration_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            detail=detail,
        )

    await _run_tx_group(
        pool,
        target_schema=target_schema,
        lock_schemas=managed,
        migration_id=item.record.migration_id,
        group=group,
        lock_policy=options.lock_policy,
        pre_commit=_pre_commit_and_complete,
    )
    assert done_rec is not None
    return done_rec


async def rollback_schema(
    pool: Pool,
    *,
    steps: int | None = None,
    to: str | None = None,
    schema: str | None = None,
    migrations: Sequence[Migration] = (),
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    options: RollbackOptions = _DEFAULT_ROLLBACK_OPTIONS,
) -> list[MigrationRecord]:
    """Roll back applied migrations newest -> oldest with atomic ledger & snapshot verification."""
    require_write_pool(pool)
    target_schema = resolve_schema(pool, schema)
    items = await plan_rollback(
        pool,
        steps=steps,
        to=to,
        schema=target_schema,
        migrations=migrations,
        online=options.online,
        verify_checksums=options.verify_checksums,
    )
    if not items:
        return []
    for item in items:
        enforce_hazards(
            item.plan, allow_destructive=allow_destructive, allow_breaking=allow_breaking
        )
    results: list[MigrationRecord] = []
    for item in items:
        results.append(
            await _execute_rollback_item(pool, item, target_schema=target_schema, options=options)
        )
    return results
