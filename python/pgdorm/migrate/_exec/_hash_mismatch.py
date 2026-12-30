"""Structured schema-difference diagnostics for snapshot hash mismatches."""

from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    DriftError,
    DriftItem,
    DriftReport,
    MigrationError,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
)
from pgdorm.migrate._exec._verify import _plan_ops_to_drift_items
from pgdorm.migrate._plan import Migration, diff_snapshots, replay_migrations_to_snapshot
from pgdorm.runtime import Pool, PostgresError


def _as_migrations(raw: Sequence[object]) -> tuple[Migration, ...]:
    return tuple(m for m in raw if isinstance(m, Migration))


async def compute_mismatch_items(
    pool: Pool,
    *,
    schema: str,
    live_snap: SchemaSnapshot,
    expected_migrations: Sequence[object],
) -> tuple[DriftItem, ...]:
    """Compute human-readable schema differences between replayed migrations and `live_snap`."""
    migs = _as_migrations(expected_migrations)
    if not migs:
        return ()
    try:
        expected = replay_migrations_to_snapshot(migs, schema=schema)
    except MigrationError:
        return ()
    try:
        canon_exp = await canonicalize_snapshot_with_pg(
            pool, expected, installed_extensions=frozenset(live_snap.extensions)
        )
    except MigrationError, PostgresError:
        canon_exp = expected
    ops = diff_snapshots(canon_exp, live_snap)
    return _plan_ops_to_drift_items(ops, live=live_snap, desired=canon_exp)


def format_mismatch_message(
    *,
    phase: str,
    version: str,
    expected_hash: str,
    actual_hash: str,
    items: Sequence[DriftItem],
    applied: bool = False,
) -> str:
    """Format a snapshot hash mismatch message with concrete differences and recovery hint."""
    header = (
        f"Snapshot hash mismatch {phase} migration '{version}': "
        f"expected {expected_hash[:12]}, got {actual_hash[:12]}"
    )
    lines = [header]
    if applied:
        lines.append(
            f"All steps of migration '{version}' committed; recorded as APPLIED (unverified)."
        )
    if items:
        lines.append("Schema differences:")
        for it in items:
            loc = f"{it.table}: " if it.table else ""
            lines.append(f"  - [{it.kind}] {loc}{it.detail}")
    lines.append(
        f"Run 'pgdorm migration upgrade --accept-schema {version}' to accept the current schema."
    )
    return "\n".join(lines)


async def build_hash_mismatch_error(
    pool: Pool,
    *,
    phase: str,
    schema: str,
    version: str,
    expected_hash: str,
    live_snap: SchemaSnapshot,
    expected_migrations: Sequence[object] = (),
    applied: bool = False,
) -> DriftError:
    """Build a `DriftError` carrying concrete schema differences and a recovery command."""
    actual_h = live_snap.canonical_hash()
    items = await compute_mismatch_items(
        pool, schema=schema, live_snap=live_snap, expected_migrations=expected_migrations
    )
    msg = format_mismatch_message(
        phase=phase,
        version=version,
        expected_hash=expected_hash,
        actual_hash=actual_h,
        items=items,
        applied=applied,
    )
    return DriftError(
        msg,
        report=DriftReport(
            schema=schema,
            items=items,
            has_baseline=True,
            recorded_hash=expected_hash,
            live_hash=actual_h,
        ),
    )
