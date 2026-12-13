"""Schema-boundary and multi-cluster snapshot hash verification helpers for `_exec`."""

from collections.abc import Sequence
from typing import Literal

from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    CrossBoundaryFk,
    DriftError,
    DriftItem,
    DriftReport,
    MigrationError,
    SchemaSnapshot,
    format_fk_closure_error,
)
from pgdorm.migrate._plan import (
    AddForeignKey,
    CreateMaterializedView,
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
    CreateOrReplaceView,
    CreateSchema,
    CreateTable,
    MigrationOp,
    detect_drift,
)
from pgdorm.model import AnyTable, RoutineSpec, SchemaLintError
from pgdorm.routine import SqlFunction
from pgdorm.runtime import Pool
from pgdorm.view import View


def require_write_pool(pool: Pool) -> None:
    if not isinstance(pool, Pool):
        raise TypeError("Migration operations require a read-write `pgdorm.Pool`, not `ReadPool`")


def forbid_reserved_schema(*schemas: str) -> None:
    if PGDORM_SCHEMA in schemas:
        raise SchemaLintError(
            f"Schema {PGDORM_SCHEMA!r} is reserved for the internal migration ledger."
        )


def resolve_schema(pool: Pool, schema: str | None) -> str:
    target = schema or pool._search_path or "public"
    forbid_reserved_schema(target)
    return target


def build_drift_report(
    target_schema: str, live: SchemaSnapshot, latest_snapshot: SchemaSnapshot | None
) -> DriftReport:
    if latest_snapshot is None:
        return DriftReport(
            schema=target_schema,
            items=(),
            invalid_indexes=live.invalid_indexes,
            unvalidated_constraints=live.unvalidated_constraints,
            has_baseline=False,
        )
    return detect_drift(latest_snapshot, live)


_SCHEMA_BEARING_OPS = (
    CreateSchema,
    CreateOrReplaceView,
    CreateMaterializedView,
    CreateOrReplaceFunction,
    CreateOrReplaceTrigger,
)


def _schemas_from_pending_ops(pending_ops: Sequence[MigrationOp]) -> set[str]:
    found: set[str] = set()
    for op in pending_ops:
        if isinstance(op, CreateTable) and op.table.schema:
            found.add(op.table.schema)
        elif isinstance(op, _SCHEMA_BEARING_OPS):
            found.add(op.schema)
    return found


def resolve_managed_schemas(
    target_schema: str,
    tables: Sequence[AnyTable],
    schemas: Sequence[str] | None = None,
    *,
    pending_ops: Sequence[MigrationOp] = (),
    views: Sequence[type[View]] = (),
    routines: Sequence[RoutineSpec] = (),
) -> tuple[str, ...]:
    """Resolve explicit managed schemas, or infer them from objects / `pending_ops`."""
    if schemas is not None:
        resolved = tuple(dict.fromkeys(schemas))
        forbid_reserved_schema(*resolved)
        return resolved
    found = {
        t.__pg_schema__ or target_schema
        for t in tables
        if not t.__pg_abstract__ and not t.__pg_read_only__ and t.__pg_temp_mode__ is None
    }
    found.update(v.__pg_schema__ or target_schema for v in views)
    for routine in routines:
        if isinstance(routine, SqlFunction):
            found.update(var.schema for var in routine.variants)
    if not found:
        found = _schemas_from_pending_ops(pending_ops)
    resolved = tuple(sorted(found)) if found else (target_schema,)
    forbid_reserved_schema(*resolved)
    return resolved


def verify_snapshot_hash(
    actual_hash: str,
    expected_hash: str,
    *,
    schema: str,
    phase: Literal["before", "after"],
    slug: str,
) -> None:
    """Raise `DriftError` when live catalog canonical hash differs from expected hash."""
    if actual_hash == expected_hash:
        return
    detail = (
        f"Migration {slug!r} expected {phase}_snapshot_hash={expected_hash[:12]}..., "
        f"live DB has {actual_hash[:12]}..."
    )
    report = DriftReport(
        schema=schema,
        items=(DriftItem(kind=f"{phase}_snapshot_hash_mismatch", table="", detail=detail),),
    )
    raise DriftError(
        f"Snapshot hash mismatch ({phase}) for migration {slug!r}: "
        f"expected {expected_hash[:12]}..., got {actual_hash[:12]}...",
        report=report,
    )


def _op_fk_violations(
    op: MigrationOp, managed_schemas: frozenset[str], default_schema: str
) -> list[CrossBoundaryFk]:
    if isinstance(op, CreateTable):
        src_schema = op.table.schema or default_schema
        return [
            CrossBoundaryFk(
                constraint_name=fk.name,
                source_schema=src_schema,
                source_table=op.table.name,
                target_schema=fk.ref_schema or src_schema,
                target_table=fk.ref_table,
                direction="outward",
            )
            for fk in op.table.foreign_keys
            if (fk.ref_schema or src_schema) not in managed_schemas
        ]
    if isinstance(op, AddForeignKey):
        src_schema = op.schema or default_schema
        ref_schema = op.fk.ref_schema or src_schema
        if ref_schema not in managed_schemas:
            return [
                CrossBoundaryFk(
                    constraint_name=op.fk.name,
                    source_schema=src_schema,
                    source_table=op.table,
                    target_schema=ref_schema,
                    target_table=op.fk.ref_table,
                    direction="outward",
                )
            ]
    return []


def check_migration_ops_fk_closure(
    ops: Sequence[MigrationOp], managed_schemas: frozenset[str], default_schema: str
) -> None:
    """Reject `CreateTable` or `AddForeignKey` ops targeting schemas outside `managed_schemas`."""
    if violations := [
        v for op in ops for v in _op_fk_violations(op, managed_schemas, default_schema)
    ]:
        raise MigrationError(format_fk_closure_error(violations, sorted(managed_schemas)))


def verify_live_snapshot_hash(
    live: SchemaSnapshot,
    expected_hash: str,
    *,
    phase: Literal["before", "after"],
    slug: str,
) -> None:
    verify_snapshot_hash(
        live.canonical_hash(), expected_hash, schema=live.schema, phase=phase, slug=slug
    )
