from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    ChecksumMismatchError,
    HistoryDivergenceError,
)
from pgdorm.migrate._exec._schema import MigrationModeType, MigrationRecord
from pgdorm.migrate._plan import Migration, compute_checksum, validate_migration_versions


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
        if not verify_checksums:
            continue
        expected_sum = compute_checksum(local.version, local.ops)
        if expected_sum != rec.checksum:
            raise ChecksumMismatchError(
                f"Checksum mismatch for applied migration {local.version!r} ({local.title}): "
                f"DB has {str(rec.checksum)[:8]}..., local has {str(expected_sum)[:8]}..."
            )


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
    max_local = max(local_by_version) if local_by_version else None
    _verify_applied_versioned(
        applied_versioned,
        local_by_version,
        verify_checksums=verify_checksums,
        allow_newer_migrations=allow_newer_migrations,
        max_local_version=max_local,
    )

    applied_versions = {r.version for r in applied}
    min_ver = baseline_rec.version if baseline_rec is not None else None
    pending = [
        m
        for m in migrations
        if (min_ver is None or m.version > min_ver) and m.version not in applied_versions
    ]
    if applied_versioned:
        latest_applied_ver = applied_versioned[-1].version
        out_of_order = next((m for m in pending if m.version < latest_applied_ver), None)
        if out_of_order is not None:
            raise HistoryDivergenceError(
                f"Unapplied migration {out_of_order.version!r} ({out_of_order.title}) precedes "
                f"already-applied version {latest_applied_ver!r}; versions must be append-only."
            )
    return pending
