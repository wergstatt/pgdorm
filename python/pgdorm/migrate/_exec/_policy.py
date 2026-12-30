"""Migration execution policies, target scopes, and dry-run plan dataclasses."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Self

from pgdorm.migrate._catalog import (
    HasSchemaAttr,
    HasTableAttr,
    HasTargetTableAttr,
    HistoryDivergenceError,
    MigrationHazard,
    MigrationPlan,
    MigrationStep,
    PythonAction,
    TableSnapshot,
    UnsafeMigrationError,
)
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
    UnmanageRole,
)
from pgdorm.migrate.enums import (
    HazardLevel,
    MigrationEventTypeEnum,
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
    accept_schema: str | None = None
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


def step_sql_identity(step: MigrationStep) -> str | None:
    """Return persisted `sql_text` identity for `step`, distinguishing named `RunPython` steps."""
    if isinstance(step.action, PythonAction):
        return f"run_python:{step.action.name}"
    return step.sql


@dataclass(frozen=True, kw_only=True, slots=True)
class StepKey:
    """Content-addressed step identity used to skip already-applied steps on retry."""

    op_kind: str
    target_table: str | None
    sql_text: str | None
    transactional: bool = True

    @classmethod
    def from_step(cls, step: MigrationStep) -> Self:
        return cls(
            op_kind=step.op_kind,
            target_table=step.target_table,
            sql_text=step_sql_identity(step),
            transactional=step.transactional,
        )


_EMPTY_APPLIED_STEPS: Mapping[StepKey, int] = MappingProxyType({})


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanRunContext:
    """Bundled post-run verification and recovery context for `_run_compiled_plan`."""

    parent_version: str | None = None
    after_hash_schemas: tuple[str, ...] = ()
    expected_after_hash: str | None = None
    tracked_roles: frozenset[str] = field(default_factory=frozenset)
    managed_roles: tuple[str, ...] | None = None
    already_applied_steps: Mapping[StepKey, int] = _EMPTY_APPLIED_STEPS
    managed_schemas: tuple[str, ...] = ()
    known_live_indexes: frozenset[tuple[str, str]] | None = None
    expected_migrations: tuple[object, ...] = ()
    accept_schema: bool = False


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
        return tuple(h for m in self.migrations for h in m.plan.hazards)


def resolve_target(
    target: MigrationTablesArg,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] | set[str] | None = None,
) -> MigrationTarget:
    """Merge a `MigrationTarget`, `Registry`, or table sequence with per-call overrides."""
    if isinstance(target, MigrationTarget):
        eff_schema = target.schema if schema is None else schema
        eff_schemas = target.schemas if schemas is None else tuple(schemas)
        eff_ignore = (
            target.ignore_tables
            if ignore_tables is None
            else target.ignore_tables | frozenset(ignore_tables)
        )
        if (eff_schema, eff_schemas, eff_ignore) == (
            target.schema,
            target.schemas,
            target.ignore_tables,
        ):
            return target
        return MigrationTarget(
            tables=target.tables, schema=eff_schema, schemas=eff_schemas, ignore_tables=eff_ignore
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


def read_only_ignore_tables(
    tables: Sequence[type], *, primary_schema: str = "public"
) -> frozenset[str]:
    """Return schema-qualified names for declared `read_only=True` tables to skip in live diffs."""
    out: set[str] = set()
    for cls in tables:
        meta = TableInfo.try_of(cls)
        if meta is not None and meta.read_only and meta.table:
            sch = meta.schema or primary_schema
            out.add(f"{sch}.{meta.table}")
    return frozenset(out)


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
    return next((c for s in schemas if (c := _check_not_reserved_schema(s))), None)


def _first_op_schema(ops: Sequence[object], default: str) -> str | None:
    return next((s for op in ops if (s := _schema_from_single_op(op, default))), None)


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
    candidates.extend(s for op in ops for s in _schemas_for_single_op(op, primary_schema))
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
    GrantRole,
    RevokeRole,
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
        if isinstance(op, (CreateRole, UnmanageRole)):
            found.add(op.name)
        elif isinstance(op, _SINGLE_ROLE_OPS):
            found.add(op.role)
        elif isinstance(op, CreatePolicy):
            found.update(op.roles)
    found.discard("PUBLIC")
    found.discard("")
    return tuple(sorted(found))


def apply_migration_role_delta(
    active: frozenset[str], ops: Sequence[object]
) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(before_tracked_roles, after_tracked_roles)` for one migration's `ops`."""
    op_roles = set(roles_from_ops(ops))
    created = {op.name for op in ops if isinstance(op, CreateRole)}
    unmanaged = {op.name for op in ops if isinstance(op, UnmanageRole)}
    before = active | (op_roles - created)
    after = (active | op_roles) - unmanaged
    return frozenset(before), frozenset(after)


def migration_replaces(mig: Migration) -> tuple[str, ...]:
    """Return the tuple of pre-squash migration versions replaced by `mig`, if any."""
    return mig.replaces


def check_replaces_state(
    mig: Migration,
    *,
    applied_vers: set[str] | Mapping[str, object],
    baseline_ver: str,
) -> bool | None:
    """Return True if satisfied by `replaces`, False if unhandled, or raise on partial squash."""
    replaces = migration_replaces(mig)
    if not replaces:
        return None
    satisfied = [v for v in replaces if v in applied_vers or (baseline_ver and v <= baseline_ver)]
    if len(satisfied) == len(replaces) and any(v != mig.version for v in replaces):
        return True
    if mig.version in applied_vers:
        return None
    if satisfied:
        missing = [v for v in replaces if v not in satisfied]
        raise HistoryDivergenceError(
            f"Migration '{mig.version}' replaces {list(replaces)}, but this database only "
            f"applied {satisfied} (missing {missing}); upgrade with the pre-squash migration "
            "files first"
        )
    return False


def active_roles_from_migrations(
    migrations: Sequence[Migration], *, through_version: str | None = None
) -> frozenset[str]:
    """Replay role additions and `UnmanageRole` ops through `through_version`."""
    active: frozenset[str] = frozenset()
    for mig in migrations:
        if through_version is not None and mig.version > through_version:
            break
        _, active = apply_migration_role_delta(active, mig.ops)
    return active
