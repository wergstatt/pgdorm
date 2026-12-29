"""Migration execution policies, target scopes, dry-run plans, and adoption option dataclasses."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.migrate._catalog import (
    HasSchemaAttr,
    HasTableAttr,
    HasTargetTableAttr,
    MigrationHazard,
    MigrationPlan,
    MigrationStep,
    NamedProto,
    TableSnapshot,
    UnsafeMigrationError,
)
from pgdorm.migrate._exec._ledger_models import LegacyMigrationRecord, MigrationRecord
from pgdorm.migrate._plan import (
    AlterDefaultPrivileges,
    CreateExtension,
    CreatePolicy,
    CreateRole,
    CreateTable,
    GrantRole,
    GrantSchema,
    GrantSchemaSequences,
    GrantTable,
    Migration,
    RevokeRole,
    RevokeSchema,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate.enums import (
    HazardLevel,
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.model import RESERVED_INTERNAL_SCHEMAS, RegistryItem, SchemaLintError, TableInfo

type MigrationTablesArg = RegistryItem | Iterable[RegistryItem] | MigrationTarget | None


@dataclass(frozen=True, kw_only=True, slots=True)
class LockPolicy:
    """Lock/statement timeout, retry, and lease policy for online DDL execution."""

    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    lease_seconds: int = 300


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPolicy:
    """Bundled safety policy controlling hazards, drift, online DDL, and schema scope."""

    online: bool = True
    verify_checksums: bool = True
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    allow_newer_migrations: bool = False
    schemas: tuple[str, ...] = ()
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    lock_policy: LockPolicy = field(default_factory=LockPolicy)

    def __post_init__(self) -> None:
        if not isinstance(self.ignore_tables, frozenset):
            object.__setattr__(self, "ignore_tables", frozenset(self.ignore_tables))
        object.__setattr__(self, "schemas", tuple(dict.fromkeys(self.schemas)))


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationTarget:
    """Target models/registry, schema(s), and ignored tables for migration execution."""

    tables: RegistryItem | Iterable[RegistryItem] = ()
    schema: str | None = None
    schemas: tuple[str, ...] = ()
    ignore_tables: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not isinstance(self.ignore_tables, frozenset):
            object.__setattr__(self, "ignore_tables", frozenset(self.ignore_tables))
        object.__setattr__(self, "schemas", tuple(dict.fromkeys(self.schemas)))


@dataclass(frozen=True, kw_only=True, slots=True)
class ManagedScope:
    """Resolved execution scope containing target schema(s), tables, roles, and grants."""

    target_schema: str
    tables: tuple[type, ...] = ()
    schemas: tuple[str, ...] = ()
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    roles: tuple[object, ...] = ()
    grants: tuple[object, ...] = ()
    extensions: tuple[object, ...] = ()
    extra_role_names: tuple[str, ...] = ()

    @property
    def role_names(self) -> tuple[str, ...]:
        seen: list[str] = []
        for r in self.roles:
            name = r.name if isinstance(r, NamedProto) else str(r)
            if name and name != "PUBLIC" and name not in seen:
                seen.append(name)
        for name in self.extra_role_names:
            if name and name != "PUBLIC" and name not in seen:
                seen.append(name)
        return tuple(seen)


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanRunContext:
    """Bundled post-run verification and recovery context for `_run_compiled_plan`."""

    parent_version: str | None = None
    after_hash_schemas: tuple[str, ...] = ()
    expected_after_hash: str | None = None
    tracked_roles: frozenset[str] = field(default_factory=frozenset)
    expected_extensions: tuple[str, ...] = ()
    already_applied_steps: frozenset[int] = field(default_factory=frozenset)
    managed_schemas: tuple[str, ...] = ()
    known_live_indexes: frozenset[tuple[str, str]] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanExecutionSpec:
    """Execution parameters for running a compiled `MigrationPlan` against PostgreSQL."""

    scope: ManagedScope
    mode: MigrationModeEnum
    policy: MigrationPolicy = field(default_factory=MigrationPolicy)
    already_applied_steps: frozenset[int] = field(default_factory=frozenset)


@dataclass(frozen=True, kw_only=True, slots=True)
class StepRecordEvent:
    """Payload for persisting a migration step record and audit event."""

    migration_record_id: int
    step_index: int
    step: MigrationStep
    status: MigrationStatusEnum
    duration_ms: int
    event_type: MigrationEventTypeEnum
    error_detail: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeStepGroup:
    """Contiguous group of migration steps executed in one transaction or standalone."""

    steps: tuple[MigrationStep, ...]
    transactional: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class PlannedMigrationUpgrade:
    """Preview of a single pending migration in `UpgradeDryRunPlan`."""

    migration: Migration
    plan: MigrationPlan
    groups: tuple[UpgradeStepGroup, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeDryRunPlan:
    """Read-only dry-run preview returned by `plan_upgrade`."""

    schema: str
    migrations: tuple[PlannedMigrationUpgrade, ...] = ()

    @property
    def is_empty(self) -> bool:
        return len(self.migrations) == 0

    @property
    def total_steps(self) -> int:
        return sum(len(m.plan.steps) for m in self.migrations)

    @property
    def hazards(self) -> tuple[MigrationHazard, ...]:
        out: list[MigrationHazard] = []
        for m in self.migrations:
            out.extend(m.plan.hazards)
        return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptOptions:
    """Options controlling Alembic / Django brownfield schema adoption."""

    versions_dir: Path | None = None
    version_table: str | None = None
    version_table_schema: str | None = None
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    as_of: Migration | str | None = None
    title: str | None = None
    render_initial: bool = False
    out_dir: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ignore_tables, frozenset):
            object.__setattr__(self, "ignore_tables", frozenset(self.ignore_tables))


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptResult:
    """Result returned by `adopt_schema` after importing legacy history and baselining."""

    source: str
    baseline_record: MigrationRecord
    legacy_records: tuple[LegacyMigrationRecord, ...] = ()
    rendered_path: str | None = None
    recommended_ignore_table: str = ""

    @property
    def baseline(self) -> MigrationRecord:
        return self.baseline_record


def resolve_target(
    target: MigrationTablesArg,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] | set[str] | None = None,
) -> MigrationTarget:
    """Merge a `MigrationTarget`, `Registry`, or table sequence with per-call overrides."""
    if isinstance(target, MigrationTarget):
        eff_schema = schema if schema is not None else target.schema
        eff_schemas = tuple(schemas) if schemas is not None else target.schemas
        eff_ignore = (
            target.ignore_tables | frozenset(ignore_tables)
            if ignore_tables is not None
            else target.ignore_tables
        )
        if (
            eff_schema == target.schema
            and eff_schemas == target.schemas
            and eff_ignore == target.ignore_tables
        ):
            return target
        return MigrationTarget(
            tables=target.tables,
            schema=eff_schema,
            schemas=eff_schemas,
            ignore_tables=eff_ignore,
        )
    return MigrationTarget(
        tables=() if target is None else target,
        schema=schema,
        schemas=tuple(schemas or ()),
        ignore_tables=frozenset(ignore_tables or ()),
    )


def _check_not_reserved_schema(sch: str) -> str:
    clean = sch.strip()
    if clean in RESERVED_INTERNAL_SCHEMAS:
        raise SchemaLintError(f"Schema '{clean}' is reserved for pgdorm internal metadata")
    return clean


def _is_skippable_table_cls(cls: type) -> bool:
    meta = TableInfo.try_of(cls)
    if meta is None:
        return False
    return bool(meta.abstract or meta.temp_mode is not None or meta.read_only)


def _schema_from_table_list(tables: Sequence[type]) -> str | None:
    for cls in tables:
        if _is_skippable_table_cls(cls):
            continue
        meta = TableInfo.try_of(cls)
        if meta is not None and meta.schema and meta.schema not in RESERVED_INTERNAL_SCHEMAS:
            return meta.schema
    return None


def _schema_from_op_table_ref(op: object) -> str | None:
    for ref in (
        op.table if isinstance(op, HasTableAttr) else None,
        op.target_table if isinstance(op, HasTargetTableAttr) else None,
    ):
        if isinstance(ref, str) and "." in ref:
            sch = ref.split(".", 1)[0]
            if sch and sch not in RESERVED_INTERNAL_SCHEMAS:
                return sch
    return None


def _schema_from_single_op(op: object, default: str) -> str | None:
    if isinstance(op, CreateExtension):
        return None
    if isinstance(op, CreateTable):
        t_sch = op.table.schema
        return t_sch if (t_sch and t_sch not in RESERVED_INTERNAL_SCHEMAS) else default
    if (
        isinstance(op, HasSchemaAttr)
        and isinstance(op.schema, str)
        and op.schema
        and op.schema not in RESERVED_INTERNAL_SCHEMAS
    ):
        return op.schema
    return _schema_from_op_table_ref(op)


def _schema_from_search_path(search_path: str | None) -> str | None:
    if not isinstance(search_path, str) or not search_path.strip():
        return None
    first = _check_not_reserved_schema(search_path.split(",")[0].strip().strip('"'))
    return first if (first and first != "$user") else None


def _first_clean_schema(schemas: Sequence[str]) -> str | None:
    for s in schemas:
        if clean := _check_not_reserved_schema(s):
            return clean
    return None


def _first_op_schema(ops: Sequence[object], default: str) -> str | None:
    for op in ops:
        if op_found := _schema_from_single_op(op, default):
            return op_found
    return None


def infer_target_schema(
    explicit_schema: str | None = None,
    search_path: str | Sequence[type] | None = None,
    *,
    schemas: Sequence[str] = (),
    tables: Sequence[type] | None = None,
    ops: Sequence[object] = (),
    default: str = "public",
) -> str:
    """Infer primary schema: explicit > search_path > schemas[0] > tables > ops > default."""
    if isinstance(search_path, Sequence) and not isinstance(search_path, str):
        tables = search_path
        search_path = None
    if explicit_schema is not None and (clean := _check_not_reserved_schema(explicit_schema)):
        return clean
    return (
        _schema_from_search_path(search_path)
        or _first_clean_schema(schemas)
        or _schema_from_table_list(tables or ())
        or _first_op_schema(ops, default)
        or default
    )


def _schemas_for_single_op(op: object, primary_schema: str) -> list[str]:
    if isinstance(op, CreateExtension):
        return []
    found: list[str] = []
    op_sch = op.schema if isinstance(op, HasSchemaAttr) and isinstance(op.schema, str) else None
    if op_sch:
        found.append(op_sch)
    tbl = op.table if isinstance(op, HasTableAttr) else None
    if isinstance(tbl, TableSnapshot):
        found.append(tbl.schema or primary_schema)
    elif isinstance(tbl, str):
        if "." in tbl:
            found.append(tbl.split(".", 1)[0])
        elif not op_sch:
            found.append(primary_schema)
    return found


def _collect_op_schemas(ops: Sequence[object], primary_schema: str) -> list[str]:
    candidates: list[str] = []
    for op in ops:
        candidates.extend(_schemas_for_single_op(op, primary_schema))
    return candidates


def resolve_managed_schemas(
    primary_schema: str,
    tables: Sequence[type],
    *,
    schemas: Sequence[str] = (),
    ops: Sequence[object] = (),
) -> tuple[str, ...]:
    """Compute the deduplicated managed schema tuple, rejecting reserved internal schemas."""
    if schemas:
        ordered = list(dict.fromkeys(c for s in schemas if (c := _check_not_reserved_schema(s))))
        return tuple(ordered) if ordered else (_check_not_reserved_schema(primary_schema),)
    candidates = [
        meta.schema
        for cls in tables
        if not _is_skippable_table_cls(cls)
        and (meta := TableInfo.try_of(cls)) is not None
        and meta.schema
    ]
    candidates.extend(_collect_op_schemas(ops, primary_schema))
    cleaned = list(dict.fromkeys(c for s in candidates if (c := _check_not_reserved_schema(s))))
    return tuple(sorted(cleaned)) if cleaned else (_check_not_reserved_schema(primary_schema),)


def enforce_policy(plan: MigrationPlan, policy: MigrationPolicy) -> None:
    """Raise `UnsafeMigrationError` if `plan` contains hazards blocked by `policy`."""
    blocked = [
        h
        for h in plan.hazards
        if (h.level is HazardLevel.DESTRUCTIVE and not policy.allow_destructive)
        or (h.level is HazardLevel.BREAKING and not policy.allow_breaking)
    ]
    if blocked:
        summary = "; ".join(f"[{h.level.label}:{h.code}] {h.message}" for h in blocked)
        raise UnsafeMigrationError(
            f"Migration '{plan.slug}' blocked by policy: {summary}",
            hazards=tuple(blocked),
        )


_SINGLE_ROLE_OPS = (
    GrantSchema,
    RevokeSchema,
    GrantTable,
    RevokeTable,
    GrantSchemaSequences,
    RevokeSchemaSequences,
    AlterDefaultPrivileges,
)


def roles_from_ops(ops: Sequence[object]) -> tuple[str, ...]:
    """Extract sorted unique non-PUBLIC role names referenced by a sequence of `MigrationOp`s."""
    found: set[str] = set()
    for op in ops:
        if isinstance(op, CreateRole):
            found.add(op.name)
        elif isinstance(op, (GrantRole, RevokeRole)):
            found.add(op.role)
            found.add(op.grantee)
        elif isinstance(op, _SINGLE_ROLE_OPS):
            found.add(op.role)
        elif isinstance(op, CreatePolicy):
            found.update(op.roles)
    found.discard("PUBLIC")
    found.discard("")
    return tuple(sorted(found))
