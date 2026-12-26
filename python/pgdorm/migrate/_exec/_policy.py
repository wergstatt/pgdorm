"""Target, policy, scope, and execution-spec dataclasses for `_exec` migration runners."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._catalog import (
    CrossBoundaryFk,
    KnownExistingCatalog,
    LockPolicy,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
    MigrationStep,
    SchemaSnapshot,
    canonicalize_snapshot_with_pg,
    enforce_closed_world_fks,
    introspect_schema,
    introspect_schemas,
    merge_extension_specs,
    raise_if_fk_violations,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._verify import infer_table_schemas
from pgdorm.migrate._plan import MigrationPlan, compile_plan, diff_snapshots
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    Extension,
    FrozenRegistry,
    Registry,
    Role,
    required_extension_specs,
)
from pgdorm.runtime import Pool, Transaction

_DEFAULT_LOCK_POLICY = LockPolicy()


def type_tables(tables: Sequence[AnyTable]) -> tuple[AnyTable, ...]:
    return tuple(
        t
        for t in tables
        if t.__pg_is_type_table__ and not t.__pg_abstract__ and not t.__pg_read_only__
    )


def unpack_schema_source(
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
) -> tuple[tuple[AnyTable, ...], tuple[Role, ...], tuple[Extension, ...]]:
    if isinstance(tables, (Registry, FrozenRegistry)):
        return tables.tables, tables.roles, tables.extensions
    return tuple(tables), (), ()


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPolicy:
    """Shared execution, lock, and hazard policy for migration runners."""

    schemas: Sequence[str] | None = None
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    verify_checksums: bool = True
    allow_newer_migrations: bool = False
    ignore_tables: frozenset[str] = frozenset()


DEFAULT_POLICY = MigrationPolicy()


@dataclass(frozen=True, kw_only=True, slots=True)
class HazardPolicy:
    allow_destructive: bool = False
    allow_breaking: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationTarget:
    """Target schema boundary and table/registry source for migration runners."""

    tables: Sequence[AnyTable] | Registry | FrozenRegistry = ()
    schema: str | None = None
    schemas: Sequence[str] | None = None
    ignore_tables: frozenset[str] = frozenset()


type TargetSource = Sequence[AnyTable] | Registry | FrozenRegistry | MigrationTarget


def resolve_target(
    source: TargetSource = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationTarget:
    """Normalize a table sequence, `Registry`, or `MigrationTarget` with optional overrides."""
    if isinstance(source, MigrationTarget):
        return MigrationTarget(
            tables=source.tables,
            schema=schema if schema is not None else source.schema,
            schemas=schemas if schemas is not None else source.schemas,
            ignore_tables=source.ignore_tables | ignore_tables,
        )
    return MigrationTarget(
        tables=source, schema=schema, schemas=schemas, ignore_tables=ignore_tables
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ManagedScope:
    target_schema: str
    tables: Sequence[AnyTable]
    schemas: Sequence[str] | None = None
    ignore_tables: frozenset[str] = frozenset()
    roles: tuple[Role, ...] = ()
    extra_role_names: tuple[str, ...] = ()
    extensions: tuple[Extension, ...] = ()
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None

    @property
    def type_tables(self) -> tuple[AnyTable, ...]:
        return type_tables(self.tables)

    @property
    def role_names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*(r.name for r in self.roles), *self.extra_role_names)))


@dataclass(frozen=True, kw_only=True, slots=True)
class StepRecordEvent:
    """Structured step persistence payload for `_pgdorm` ledger writes."""

    migration_record_id: int
    step_index: int
    step: MigrationStep
    status: MigrationStatusEnum
    duration_ms: int
    event_type: MigrationEventTypeEnum
    detail: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanExecutionSpec:
    """Execution parameters for `execute_plan(pool, plan, spec=...)`."""

    scope: ManagedScope
    mode: MigrationModeEnum
    parent_version: str | None = None
    policy: MigrationPolicy = DEFAULT_POLICY
    verify_after: Callable[[SchemaSnapshot], None] | None = None
    already_applied_steps: frozenset[int] = frozenset()


def preserve_live_rls(target: SchemaSnapshot, live: SchemaSnapshot) -> SchemaSnapshot:
    """Carry live imperative RLS/policy state onto non-declarative tables in a model snapshot."""
    updated = {
        k: replace(
            tbl,
            rls_enabled=live_t.rls_enabled,
            rls_forced=live_t.rls_forced,
            policies=live_t.policies,
        )
        if not (tbl.rls_enabled or tbl.rls_forced or tbl.policies)
        and (live_t := live.tables.get(k)) is not None
        and live_t.partition_by == tbl.partition_by
        and (live_t.rls_enabled or live_t.rls_forced or live_t.policies)
        else tbl
        for k, tbl in target.tables.items()
    }
    return replace(target, tables=updated)


def snapshot_invalid_index_keys(live: SchemaSnapshot) -> frozenset[tuple[str, str]]:
    """Return `(schema_name, index_name)` pairs for invalid indexes in `live`."""
    return frozenset(
        (tbl.schema or live.schema, idx.name)
        for tbl in live.tables.values()
        for idx in tbl.indexes
        if not idx.valid
    )


async def introspect_for_tables(
    conn: Pool | Transaction,
    target_schema: str,
    tables: Sequence[AnyTable],
    ignore_tables: frozenset[str],
    tts: Sequence[AnyTable],
    *,
    schemas: Sequence[str] | None = None,
    roles: Sequence[str] = (),
) -> SchemaSnapshot:
    eff_schemas = (
        tuple(dict.fromkeys(schemas)) if schemas else infer_table_schemas(tables, target_schema)
    )
    if len(eff_schemas) > 1:
        return await introspect_schemas(
            conn,
            eff_schemas,
            default_schema=target_schema,
            ignore_tables=ignore_tables,
            type_tables=tts,
            roles=roles,
        )
    sch = eff_schemas[0]
    return await introspect_schema(
        conn, sch, ignore_tables=ignore_tables, type_tables=tts, roles=roles
    )


async def introspect_scope(conn: Pool | Transaction, scope: ManagedScope) -> SchemaSnapshot:
    """Introspect live PostgreSQL catalog matching `scope`."""
    return await introspect_for_tables(
        conn,
        scope.target_schema,
        scope.tables,
        scope.ignore_tables,
        scope.type_tables,
        schemas=scope.schemas,
        roles=scope.role_names,
    )


async def plan_with_snapshot(
    pool: Pool,
    scope: ManagedScope,
    *,
    title: str,
    online: bool,
    before_snapshot: SchemaSnapshot | None = None,
    live_violations: Sequence[CrossBoundaryFk] | None = None,
) -> MigrationPlan:
    managed = tuple(scope.schemas) if scope.schemas else (scope.target_schema,)
    live = (
        before_snapshot
        if before_snapshot is not None
        else await introspect_scope(pool, replace(scope, schemas=managed))
    )
    raw_desired = snapshot_from_tables(
        *scope.tables,
        schema=scope.target_schema,
        roles=scope.roles,
        extensions=scope.extensions,
    )
    if live_violations is not None:
        raise_if_fk_violations(managed, desired=raw_desired, live_violations=live_violations)
    else:
        await enforce_closed_world_fks(
            pool,
            managed,
            desired=raw_desired,
            skip_live_check=(not live.tables and not scope.ignore_tables),
        )
    known_existing = (
        KnownExistingCatalog(
            schemas=frozenset(live.schemas or ((live.schema,) if live.tables else ())),
            rels=frozenset((t.schema or live.schema, t.name) for t in live.tables.values()),
            cols_by_rel={
                (t.schema or live.schema, t.name): frozenset(c.name for c in t.columns)
                for t in live.tables.values()
            },
        )
        if not scope.ignore_tables
        else None
    )
    canon_desired = await canonicalize_snapshot_with_pg(
        pool,
        raw_desired,
        installed_extensions=frozenset(live.extensions),
        known_existing=known_existing,
    )
    all_exts = merge_extension_specs(required_extension_specs(scope.tables), scope.extensions)
    ext_schemas = {e.name: e.schema for e in all_exts if e.schema != EXTENSION_SCHEMA}
    exts = tuple(sorted(set(live.extensions) | set(canon_desired.extensions)))
    ops = diff_snapshots(
        live,
        raw_desired,
        canonical_desired=canon_desired,
        extension_schemas=ext_schemas,
    )
    after_snap = replace(canon_desired, extensions=exts)
    return compile_plan(
        ops,
        schema=scope.target_schema,
        title=title,
        online=online,
        target_snapshot=after_snap,
        current_snapshot=live,
    )
