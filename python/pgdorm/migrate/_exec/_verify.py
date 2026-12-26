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
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import (
    AddForeignKey,
    AlterDefaultPrivileges,
    CreateAppendOnlyTrigger,
    CreatePartitions,
    CreatePolicy,
    CreateRole,
    CreateSchema,
    CreateTable,
    DropAppendOnlyTrigger,
    DropConstraint,
    DropTable,
    GrantRole,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    MigrationOp,
    RenameColumn,
    RenameTable,
    RevokeRole,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
    RunPython,
    SyncTypeTable,
    detect_drift,
)
from pgdorm.model import AnyTable, SchemaLintError
from pgdorm.runtime import Pool, ReadPool


def require_write_pool(pool: Pool) -> None:
    if not isinstance(pool, Pool):
        raise TypeError("Migration operations require a read-write `pgdorm.Pool`, not `ReadPool`")


def forbid_reserved_schema(*schemas: str) -> None:
    if PGDORM_SCHEMA in schemas:
        raise SchemaLintError(
            f"Schema {PGDORM_SCHEMA!r} is reserved for the internal migration ledger."
        )


_SCOPED_OPS = (
    AddForeignKey,
    CreateAppendOnlyTrigger,
    CreatePartitions,
    DropAppendOnlyTrigger,
    DropConstraint,
    DropTable,
    GrantTable,
    RenameColumn,
    RenameTable,
    RevokeTable,
    SyncTypeTable,
)
_SCHEMA_OPS = (
    AlterDefaultPrivileges,
    CreateSchema,
    GrantSchema,
    GrantSchemaSequences,
    RevokeSchema,
    RevokeSchemaSequences,
)
_ROLE_PRIV_OPS = (
    AlterDefaultPrivileges,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
)
_ROLE_PAIR_OPS = (GrantRole, RevokeRole)


def _role_name(val: object) -> str:
    assert isinstance(val, str)
    return val


def roles_from_ops(ops: Sequence[MigrationOp]) -> tuple[str, ...]:
    """Extract sorted distinct non-PUBLIC PostgreSQL role names referenced by `ops`."""
    found: set[str] = set()
    for op in ops:
        if isinstance(op, CreateRole):
            found.add(_role_name(op.name))
        elif isinstance(op, _ROLE_PAIR_OPS):
            found.add(_role_name(op.role))
            found.add(_role_name(op.grantee))
        elif isinstance(op, _ROLE_PRIV_OPS):
            role = _role_name(op.role)
            if role != "PUBLIC":
                found.add(role)
        elif isinstance(op, CreatePolicy):
            found.update(r for r in op.roles if r != "PUBLIC")
    return tuple(sorted(found))


def _explicit_schema_from_op(op: MigrationOp) -> str | None:
    if isinstance(op, CreateTable):
        return op.table.schema or None
    if isinstance(op, _SCHEMA_OPS):
        return op.schema
    if isinstance(op, _SCOPED_OPS) and op.schema:
        return op.schema
    if not isinstance(op, RunPython) and (target := op.target_table) is not None and "." in target:
        return target.split(".", 1)[0]
    return None


def _first_explicit_table_schema(tables: Sequence[AnyTable]) -> tuple[bool, str | None]:
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        return True, tbl.__pg_schema__
    return False, None


def _first_explicit_op_schema(ops: Sequence[MigrationOp]) -> str | None:
    for op in ops:
        if isinstance(op, CreateTable) and not op.table.schema:
            return None
        if (sch := _explicit_schema_from_op(op)) is not None:
            return sch
    return None


def _first_explicit_schema(
    tables: Sequence[AnyTable],
    schemas: Sequence[str] | None,
    ops: Sequence[MigrationOp],
) -> str | None:
    if schemas:
        return schemas[0]
    has_phys, tbl_schema = _first_explicit_table_schema(tables)
    if has_phys:
        return tbl_schema
    return _first_explicit_op_schema(ops)


def infer_target_schema(
    schema: str | None,
    search_path: str | None = None,
    *,
    tables: Sequence[AnyTable] = (),
    schemas: Sequence[str] | None = None,
    ops: Sequence[MigrationOp] = (),
) -> str:
    target = schema or search_path or _first_explicit_schema(tables, schemas, ops) or "public"
    forbid_reserved_schema(target)
    return target


def infer_table_schemas(tables: Sequence[AnyTable], default_schema: str) -> tuple[str, ...]:
    """Return sorted unique schemas of concrete managed tables, defaulting to `default_schema`."""
    found = {
        tbl.__pg_schema__ or default_schema
        for tbl in tables
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None)
    }
    return tuple(sorted(found)) if found else (default_schema,)


def resolve_schema(
    pool: ReadPool,
    schema: str | None,
    *,
    tables: Sequence[AnyTable] = (),
    schemas: Sequence[str] | None = None,
    ops: Sequence[MigrationOp] = (),
) -> str:
    return infer_target_schema(schema, pool.search_path, tables=tables, schemas=schemas, ops=ops)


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
    expected: SchemaSnapshot | None = None,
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
        detailed = detect_drift(expected, live).items if expected is not None else ()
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


def _schemas_from_ops(ops: Sequence[MigrationOp], target_schema: str) -> set[str]:
    found: set[str] = set()
    for op in ops:
        if (sch := _explicit_schema_from_op(op)) is not None:
            found.add(sch)
        elif not isinstance(op, RunPython) and op.target_table is not None:
            found.add(target_schema)
    return found


def resolve_managed_schemas(
    target_schema: str,
    tables: Sequence[AnyTable],
    schemas: Sequence[str] | None = None,
    *,
    ops: Sequence[MigrationOp] = (),
) -> tuple[str, ...]:
    """Resolve explicit managed schemas, or infer them from tables / migration `ops`."""
    if schemas is not None:
        resolved = tuple(dict.fromkeys(schemas))
        forbid_reserved_schema(*resolved)
        return resolved
    found = set(infer_table_schemas(tables, target_schema)) if tables else set()
    found |= _schemas_from_ops(ops, target_schema)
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
                    source_table=op._table_str(),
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
