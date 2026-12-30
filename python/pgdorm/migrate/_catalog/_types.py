"""Core migration error types, execution actions, steps, hazards, plans, and drift reports."""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Protocol, runtime_checkable
from uuid import UUID

from pgdorm.migrate._catalog._errors import MigrationError
from pgdorm.migrate._catalog._snap_index import IndexSnapshot
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.model import (
    Extension,
    Grant,
    Role,
    validate_storage_param_key,
    validate_storage_param_value,
)
from pgdorm.query import CompiledQuery
from pgdorm.query._internal import CompiledDdl

PGDORM_SCHEMA = "_pgdm"


class UnsafeMigrationError(MigrationError):
    """Raised when a migration plan contains hazards blocked by the active `MigrationPolicy`."""

    def __init__(
        self,
        message: str,
        *,
        hazards: tuple[MigrationHazard, ...] = (),
    ) -> None:
        super().__init__(message)
        self.hazards = hazards


class DriftError(MigrationError):
    """Raised when live database schema drifts from the recorded ledger or target models."""

    def __init__(self, message: str, *, report: DriftReport) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndexDdlSpec:
    """Typed specification for compiling a `CREATE [UNIQUE] INDEX` DDL statement."""

    schema: str
    table: str
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    concurrently: bool = False
    if_not_exists: bool = True
    using: str = "btree"
    where_sql: str | None = None
    nulls_not_distinct: bool = False
    column_orders: tuple[str, ...] = ()
    opclasses: tuple[str | None, ...] = ()
    exprs: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()
    only: bool = False

    def __post_init__(self) -> None:
        if self.storage_params:
            object.__setattr__(
                self,
                "storage_params",
                tuple(
                    (validate_storage_param_key(k), validate_storage_param_value(v))
                    for k, v in self.storage_params
                ),
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionedIndexTarget:
    """Metadata describing a parent partitioned index built online across child partitions."""

    schema: str
    table: str
    index: IndexSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlAction:
    """Compiled DDL statement action executed by a `MigrationStep`."""

    ddl: CompiledDdl
    concurrent_index: tuple[str, str] | None = None
    partitioned_index: PartitionedIndexTarget | None = None

    @property
    def sql(self) -> str:
        return str(self.ddl.sql)


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryAction:
    """Typed ORM query action (e.g. `SyncTypeTable` upsert) executed by a `MigrationStep`."""

    query: CompiledQuery

    @property
    def sql(self) -> str:
        return str(self.query.sql)


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonAction:
    """Async Python callback action executed during a `RunPython` migration step."""

    name: str
    fn: Callable[..., Awaitable[None]]
    atomic: bool = True


type StepAction = DdlAction | QueryAction | PythonAction


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    """Static safety warning or blocker attached to a compiled `MigrationPlan`."""

    level: HazardLevel
    code: str
    message: str
    table: str | None = None
    column: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstraintPrecheckSpec:
    """Typed spec for pre-checking violating rows before adding a NOT VALID constraint."""

    kind: str
    schema: str
    table: str
    constraint_name: str
    columns: tuple[str, ...] = ()
    check_expr_sql: str | None = None
    ref_schema: str | None = None
    ref_table: str | None = None
    ref_columns: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    """Single compiled executable step inside a `MigrationPlan`."""

    op_kind: str
    description: str
    action: StepAction
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    transactional: bool = True
    separate_tx: bool = False
    retry_on_lock_timeout: bool = True
    idempotent_if_exists: bool = False
    target_table: str | None = None
    target_schema: str | None = None
    precheck: ConstraintPrecheckSpec | None = None
    adds_constraint: tuple[str, str, str] | None = None
    cleanup_constraint: tuple[str, str, str] | None = None

    @property
    def sql(self) -> str | None:
        if isinstance(self.action, (DdlAction, QueryAction)):
            return self.action.sql
        return None


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossBoundaryFk:
    """Foreign key crossing into or out of the managed schema boundary."""

    direction: str
    source_schema: str
    source_table: str
    constraint_name: str
    target_schema: str
    target_table: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    """Single discrepancy detected between recorded/desired and live schema snapshots."""

    kind: str
    table: str | None = None
    detail: str = ""
    schema: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    """Result of comparing live database schema against expected schema state."""

    schema: str
    items: tuple[DriftItem, ...] = ()
    pending: tuple[DriftItem, ...] = ()
    has_baseline: bool = True
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()
    recorded_hash: str | None = None
    live_hash: str | None = None

    @property
    def in_sync(self) -> bool:
        return (
            not self.items
            and not self.pending
            and not self.invalid_indexes
            and not self.unvalidated_constraints
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    """Typed dependency edge key produced or required by a `MigrationOp`."""

    kind: str
    schema: str
    table: str
    name: str = ""
    state: DependencyState = DependencyState.PRESENT


class PlanOp(Protocol):
    """Structural protocol satisfied by every migration operation in `_plan`."""

    op_kind: ClassVar[str]

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]: ...
    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]: ...
    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]: ...
    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    """Compiled, hazard-checked migration plan ready for preview, render, or execution."""

    version: str
    title: str
    schema: str = "public"
    slug: str = ""
    checksum: UUID = field(default_factory=lambda: UUID(int=0))
    ops: tuple[PlanOp, ...] = ()
    steps: tuple[MigrationStep, ...] = ()
    hazards: tuple[MigrationHazard, ...] = ()
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None
    replaces: tuple[str, ...] = ()
    target_snapshot: SchemaSnapshot | None = None
    schemas: tuple[str, ...] = field(default=())
    atomic: bool = False

    def __post_init__(self) -> None:
        if not self.slug:
            clean = "".join(c if c.isalnum() else "_" for c in self.title.lower()).strip("_")
            object.__setattr__(self, "slug", f"{self.version}_{clean}" if clean else self.version)

    @property
    def is_empty(self) -> bool:
        return len(self.steps) == 0 and len(self.ops) == 0

    @property
    def has_destructive(self) -> bool:
        return any(h.level is HazardLevel.DESTRUCTIVE for h in self.hazards)

    @property
    def has_breaking(self) -> bool:
        return any(h.level is HazardLevel.BREAKING for h in self.hazards)


@runtime_checkable
class NamedProto(Protocol):
    @property
    def name(self) -> str: ...


@runtime_checkable
class HasSchemaAttr(Protocol):
    schema: str | None


@runtime_checkable
class HasTableAttr(Protocol):
    table: object


@runtime_checkable
class HasTargetTableAttr(Protocol):
    target_table: str | None


@runtime_checkable
class HasTablesProto(Protocol):
    @property
    def tables(self) -> Iterable[object]: ...


@runtime_checkable
class HasRolesProto(Protocol):
    @property
    def roles(self) -> Iterable[Role]: ...


@runtime_checkable
class HasRoleGrantsProto(Protocol):
    @property
    def role_grants(self) -> Mapping[Role, tuple[Grant, ...]]: ...


@runtime_checkable
class HasGrantsProto(Protocol):
    @property
    def grants(self) -> Iterable[Grant]: ...


@runtime_checkable
class HasExtensionsProto(Protocol):
    @property
    def extensions(self) -> Iterable[Extension | str]: ...


@runtime_checkable
class HasOpKind(Protocol):
    op_kind: str


@runtime_checkable
class HasEngineProto(Protocol):
    _engine: object


@runtime_checkable
class HasSearchPathProto(Protocol):
    @property
    def search_path(self) -> str | None: ...
