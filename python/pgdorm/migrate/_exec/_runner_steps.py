"""Migration ledger fetching, history validation, and pending plan compilation helpers."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from uuid import UUID

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    CrossBoundaryFk,
    DriftError,
    HistoryDivergenceError,
    MigrationError,
    SchemaSnapshot,
    cross_boundary_fk_query,
    find_live_cross_boundary_fks,
    parse_cross_boundary_fk_rows,
    raise_if_fk_violations,
)
from pgdorm.migrate._exec._ledger import (
    _applied_and_failed_query,
    _applied_query,
    fetch_failed_attempt_steps,
    forget_layout,
    is_stale_ledger_error,
    knows_current_layout,
    latest_applied,
    latest_failed_after,
    list_applied,
    list_applied_and_failed,
)
from pgdorm.migrate._exec._policy import (
    DEFAULT_POLICY,
    HazardPolicy,
    ManagedScope,
    MigrationPolicy,
    MigrationTarget,
    unpack_schema_source,
)
from pgdorm.migrate._exec._schema import MigrationModeType, MigrationRecord, MigrationStatusType
from pgdorm.migrate._exec._step_groups import enforce_hazards
from pgdorm.migrate._exec._verify import (
    build_drift_report,
    check_migration_ops_fk_closure,
    resolve_managed_schemas,
    resolve_schema,
)
from pgdorm.migrate._plan import (
    Migration,
    MigrationOp,
    MigrationPlan,
    compile_plan,
    compute_checksum,
    validate_migration_versions,
)
from pgdorm.query import Select
from pgdorm.runtime import Pool, ReadPool

_DEFAULT_POLICY = DEFAULT_POLICY


class _Unset:
    pass


_UNSET = _Unset()


def _select_record_query(
    target_schema: str, *, include_failed: bool, latest_only: bool
) -> Select[MigrationRecord]:
    if latest_only:
        return _applied_query(target_schema, desc=True).limit(1)
    if include_failed:
        return _applied_and_failed_query(target_schema)
    return _applied_query(target_schema)


async def _fetch_records_fallback(
    pool: ReadPool, target_schema: str, *, include_failed: bool, latest_only: bool
) -> list[MigrationRecord]:
    if latest_only:
        rec = await latest_applied(pool, target_schema=target_schema)
        return [rec] if rec is not None else []
    if include_failed:
        return await list_applied_and_failed(pool, target_schema=target_schema)
    return await list_applied(pool, target_schema=target_schema)


async def _fetch_records_and_fks(
    pool: ReadPool,
    target_schema: str,
    managed: Sequence[str],
    *,
    include_failed: bool = False,
    skip_fk: bool = False,
    latest_only: bool = False,
) -> tuple[list[MigrationRecord], tuple[CrossBoundaryFk, ...]]:
    """Fetch ledger rows and cross-boundary FKs in 1 RTT when the ledger layout is cached."""
    fk_query = None if skip_fk else cross_boundary_fk_query(managed)
    if knows_current_layout(pool) and fk_query is not None:
        rec_query = _select_record_query(
            target_schema, include_failed=include_failed, latest_only=latest_only
        )
        try:
            async with pool.pipeline() as pipe:
                h_recs = pipe.add(rec_query)
                h_fks = pipe.add(fk_query)
            return h_recs.all(), parse_cross_boundary_fk_rows(h_fks.all(), managed)
        except PostgresError as exc:  # pragma: no cover - stale ledger retry
            if not is_stale_ledger_error(exc):
                raise
            forget_layout(pool)
    records = await _fetch_records_fallback(
        pool, target_schema, include_failed=include_failed, latest_only=latest_only
    )
    violations = () if skip_fk else await find_live_cross_boundary_fks(pool, managed)
    return records, violations


async def _load_failed_steps_if_needed(
    pool: Pool,
    target_schema: str,
    all_records: Sequence[MigrationRecord],
    applied: Sequence[MigrationRecord],
    compiled: Sequence[tuple[Migration, MigrationPlan]],
) -> dict[tuple[str, UUID], frozenset[int]]:
    min_applied_id = applied[-1].migration_record_id if applied else 0
    has_recent_failure = any(
        r.migration_status_type_id is MigrationStatusType.FAILED
        and r.migration_record_id > min_applied_id
        for r in all_records
    )
    if not (has_recent_failure and compiled):
        return {}
    return await fetch_failed_attempt_steps(
        pool, target_schema, min_applied_id, [mig.version for mig, _ in compiled]
    )


def _effective_schemas(
    schemas: Sequence[str] | None, policy: MigrationPolicy
) -> Sequence[str] | None:
    return schemas if schemas is not None else policy.schemas


def validate_migrations(migrations: Sequence[object], *, caller: str) -> None:
    """Reject non-`pgdm.Migration` entries (especially persisted `MigrationRecord` rows)."""
    for idx, item in enumerate(migrations):
        if isinstance(item, Migration):
            continue
        if isinstance(item, MigrationRecord):
            raise TypeError(
                f"{caller}() migrations[{idx}] is a persisted MigrationRecord "
                f"(version={item.version!r}): baseline_schema() / sync_schema() return "
                "persisted MigrationRecord rows, not pgdm.Migration definitions — "
                "omit them from migrations=."
            )
        raise TypeError(
            f"{caller}() migrations[{idx}] must be a pgdm.Migration definition, "
            f"got {type(item).__name__}."
        )


def _collect_chain_ops(migrations: Sequence[Migration]) -> tuple[MigrationOp, ...]:
    return tuple(op for m in migrations for op in m.ops)


def _compile_pending_plans(
    pending: Sequence[Migration],
    *,
    target_schema: str,
    online: bool,
    managed: frozenset[str],
    hazards: HazardPolicy | None,
) -> list[tuple[Migration, MigrationPlan]]:
    compiled = [
        (
            m,
            replace(
                compile_plan(
                    m.ops,
                    schema=target_schema,
                    version=m.version,
                    title=m.title,
                    online=online,
                ),
                before_snapshot_hash=m.before_snapshot_hash,
                after_snapshot_hash=m.after_snapshot_hash,
            ),
        )
        for m in pending
    ]
    for mig, plan in compiled:
        check_migration_ops_fk_closure(mig.ops, managed, target_schema)
        if hazards is not None:
            enforce_hazards(
                plan,
                allow_destructive=hazards.allow_destructive,
                allow_breaking=hazards.allow_breaking,
            )
    return compiled


def _verify_applied_versioned(
    applied_versioned: Sequence[MigrationRecord],
    local_by_version: dict[str, Migration],
    *,
    verify_checksums: bool,
    allow_newer_migrations: bool,
    max_local_version: str | None,
) -> None:
    for rec in applied_versioned:
        local = local_by_version.get(rec.version)
        if local is None:
            if allow_newer_migrations and (
                max_local_version is None or rec.version > max_local_version
            ):
                continue
            raise HistoryDivergenceError(
                f"Applied migration {rec.version!r} ({rec.title}) is missing from local "
                "migrations list."
            )
        if (
            verify_checksums
            and (expected_sum := compute_checksum(local.version, local.ops)) != rec.checksum
        ):
            raise ChecksumMismatchError(
                f"Checksum mismatch for applied migration {local.version!r} ({local.title}): "
                f"DB has {str(rec.checksum)[:8]}..., local has {str(expected_sum)[:8]}..."
            )


def _filter_pending_with_baseline(
    migrations: Sequence[Migration],
    applied_versions: set[str],
    baseline_rec: MigrationRecord | None,
    local_by_version: Mapping[str, Migration],
) -> list[Migration]:
    if baseline_rec is None:
        return [m for m in migrations if m.version not in applied_versions]
    if baseline_rec.version in local_by_version:
        return [
            m
            for m in migrations
            if m.version > baseline_rec.version and m.version not in applied_versions
        ]
    pre_baseline = [
        m
        for m in migrations
        if m.version <= baseline_rec.version and m.version not in applied_versions
    ]
    if pre_baseline:
        first = pre_baseline[0]
        raise HistoryDivergenceError(
            f"Unapplied local migration {first.version!r} ({first.title}) sorts <= "
            f"baseline version {baseline_rec.version!r}; mint a newer version with "
            "`pgdm.new_migration_version()` or re-baseline with `baseline --as-of <version>`."
        )
    return [m for m in migrations if m.version not in applied_versions]


def resolve_pending_migrations(
    migrations: Sequence[Migration],
    applied: Sequence[MigrationRecord],
    *,
    verify_checksums: bool,
    allow_newer_migrations: bool = False,
) -> list[Migration]:
    """Validate linear history + checksums and return ordered unapplied migrations."""
    validate_migration_versions([m.version for m in migrations])
    applied_versioned = [
        r for r in applied if r.migration_mode_type_id is MigrationModeType.VERSIONED
    ]
    baseline_rec = next(
        (r for r in reversed(applied) if r.migration_mode_type_id is MigrationModeType.BASELINE),
        None,
    )
    local_by_version = {m.version: m for m in migrations}
    _verify_applied_versioned(
        applied_versioned,
        local_by_version,
        verify_checksums=verify_checksums,
        allow_newer_migrations=allow_newer_migrations,
        max_local_version=max(local_by_version) if local_by_version else None,
    )

    applied_versions = {r.version for r in applied}
    pending = _filter_pending_with_baseline(
        migrations, applied_versions, baseline_rec, local_by_version
    )
    if applied_versioned:
        latest_applied_ver = applied_versioned[-1].version
        if (
            out_of_order := next((m for m in pending if m.version < latest_applied_ver), None)
        ) is not None:
            raise HistoryDivergenceError(
                f"Unapplied migration {out_of_order.version!r} ({out_of_order.title}) precedes "
                f"already-applied version {latest_applied_ver!r}; versions must be append-only."
            )
    return pending


def _with_before_hash(plan: MigrationPlan, eff_before_hash: str | None) -> MigrationPlan:
    if eff_before_hash is not None and plan.before_snapshot_hash != eff_before_hash:
        return replace(plan, before_snapshot_hash=eff_before_hash)
    return plan


def _filter_pending_to(
    pending: list[Migration], migrations: Sequence[Migration], to: str | None
) -> list[Migration]:
    if to is None:
        return pending
    known_versions = {m.version for m in migrations}
    if to not in known_versions:
        raise MigrationError(
            f"Unknown target migration version {to!r}; available: {sorted(known_versions)!r}"
        )
    return [m for m in pending if m.version <= to]


async def check_sync_drift(
    pool: Pool,
    scope: ManagedScope,
    live: SchemaSnapshot,
    latest: MigrationRecord | None,
) -> bool:
    """Verify live DB matches ledger; return True when resuming an interrupted SYNC."""
    report = build_drift_report(scope.target_schema, live, latest, tts=scope.type_tables)
    if report.in_sync:
        return False
    min_id = latest.migration_record_id if latest is not None else 0
    failed = await latest_failed_after(pool, target_schema=scope.target_schema, min_id=min_id)
    expected_before = latest.after_snapshot_hash if latest is not None else None
    if (
        failed is not None
        and failed.migration_mode_type_id is MigrationModeType.SYNC
        and failed.before_snapshot_hash == expected_before
    ):
        return True
    total = len(report.items) + len(report.invalid_indexes) + len(report.unvalidated_constraints)
    if failed is not None:
        err_msg = f" ({failed.error_detail})" if failed.error_detail else ""
        raise DriftError(
            f"Schema drift detected in {scope.target_schema!r} after failed migration "
            f"{failed.slug!r}{err_msg} ({total} difference(s)); re-run upgrade_schema() "
            "or pass policy=MigrationPolicy(allow_drift=True).",
            report=report,
        )
    raise DriftError(
        f"Out-of-band schema drift detected in {scope.target_schema!r} "
        f"({total} difference(s)); inspect check_drift() or pass "
        "policy=MigrationPolicy(allow_drift=True).",
        report=report,
    )


async def prepare_pending_plans(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    target: MigrationTarget,
    to: str | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
    dry_run: bool = False,
) -> tuple[
    str,
    tuple[str, ...],
    list[MigrationRecord],
    list[MigrationRecord],
    list[tuple[Migration, MigrationPlan]],
]:
    """Validate, check FK closure, and compile pending migrations (shared by upgrade & dry-run)."""
    caller = "plan_upgrade" if dry_run else "upgrade_schema"
    validate_migrations(migrations, caller=caller)
    phys_tables, _, _ = unpack_schema_source(target.tables)
    eff_schemas = _effective_schemas(target.schemas, policy)
    all_ops = _collect_chain_ops(migrations)
    target_schema = resolve_schema(
        pool, target.schema, tables=phys_tables, schemas=eff_schemas, ops=all_ops
    )
    managed = resolve_managed_schemas(target_schema, phys_tables, eff_schemas, ops=all_ops)
    all_records, live_violations = await _fetch_records_and_fks(
        pool, target_schema, managed, include_failed=not dry_run
    )
    applied = [r for r in all_records if r.migration_status_type_id is MigrationStatusType.APPLIED]
    pending = _filter_pending_to(
        resolve_pending_migrations(
            migrations,
            applied,
            verify_checksums=policy.verify_checksums,
            allow_newer_migrations=policy.allow_newer_migrations,
        ),
        migrations,
        to,
    )
    raise_if_fk_violations(managed, live_violations=live_violations)
    hazards = (
        None
        if dry_run
        else HazardPolicy(
            allow_destructive=policy.allow_destructive,
            allow_breaking=policy.allow_breaking,
        )
    )
    compiled = _compile_pending_plans(
        pending,
        target_schema=target_schema,
        online=policy.online,
        managed=frozenset(managed),
        hazards=hazards,
    )
    return target_schema, managed, all_records, applied, compiled
