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
    snapshot_from_tables,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import (
    AddForeignKey,
    CreateSchema,
    CreateTable,
    MigrationOp,
    detect_drift,
)
from pgdorm.model import AnyTable, SchemaLintError
from pgdorm.runtime import Pool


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


def _wiped_type_table_items(
    live: SchemaSnapshot, tts: Sequence[AnyTable], default_schema: str
) -> list[DriftItem]:
    items: list[DriftItem] = []
    for tbl in tts:
        t_schema = tbl.__pg_schema__ or default_schema
        live_tbl = live.tables.get(tbl.__pg_table__) or live.tables.get(
            f"{t_schema}.{tbl.__pg_table__}"
        )
        if live_tbl is not None and not live_tbl.type_seeds:
            items.append(
                DriftItem(
                    kind="sync_type_table",
                    table=tbl.__pg_table__,
                    detail="TypeTable rows differ from last recorded snapshot (all rows missing)",
                )
            )
    return items


def build_drift_report(
    target_schema: str,
    live: SchemaSnapshot,
    latest: MigrationRecord | None,
    *,
    tables: Sequence[AnyTable] = (),
    tts: Sequence[AnyTable] = (),
) -> DriftReport:
    if latest is None:
        return DriftReport(
            schema=target_schema,
            items=(),
            invalid_indexes=live.invalid_indexes,
            unvalidated_constraints=live.unvalidated_constraints,
            has_baseline=False,
        )
    items: list[DriftItem] = []
    live_hash = live.canonical_hash()
    if latest.after_snapshot_hash is not None and live_hash != latest.after_snapshot_hash:
        detailed = (
            detect_drift(
                snapshot_from_tables(*tables, schema=live.schema),
                live,
            ).items
            if tables
            else ()
        )
        if detailed:
            items.extend(detailed)
        else:
            items.append(
                DriftItem(
                    kind="snapshot_hash_mismatch",
                    table="",
                    detail=(
                        f"Live DB canonical hash {live_hash[:12]}... differs from last recorded "
                        f"migration {latest.slug!r} ({latest.after_snapshot_hash[:12]}...)"
                    ),
                )
            )
    seen_sync = {(it.kind, it.table) for it in items}
    items.extend(
        it
        for it in _wiped_type_table_items(live, tts, target_schema)
        if (it.kind, it.table) not in seen_sync
    )
    return DriftReport(
        schema=live.schema,
        items=tuple(items),
        invalid_indexes=live.invalid_indexes,
        unvalidated_constraints=live.unvalidated_constraints,
        has_baseline=True,
    )


def _schemas_from_pending_ops(pending_ops: Sequence[MigrationOp]) -> set[str]:
    found: set[str] = set()
    for op in pending_ops:
        if isinstance(op, CreateTable) and op.table.schema:
            found.add(op.table.schema)
        elif isinstance(op, CreateSchema):
            found.add(op.schema)
    return found


def resolve_managed_schemas(
    target_schema: str,
    tables: Sequence[AnyTable],
    schemas: Sequence[str] | None = None,
    *,
    pending_ops: Sequence[MigrationOp] = (),
) -> tuple[str, ...]:
    """Resolve explicit managed schemas, or infer them from tables / `pending_ops`."""
    if schemas is not None:
        resolved = tuple(dict.fromkeys(schemas))
        forbid_reserved_schema(*resolved)
        return resolved
    found = {
        t.__pg_schema__ or target_schema
        for t in tables
        if not t.__pg_abstract__ and not t.__pg_read_only__ and t.__pg_temp_mode__ is None
    }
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
