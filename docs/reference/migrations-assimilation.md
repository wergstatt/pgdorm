# Migrations: Schema Onboarding & Assimilation

Brownfield schema auditing (`audit_schema`), scaffolding (`scaffold_from_db`), `AdoptionMap`, phased adoption planning, and rename impact warnings. See the [Assimilation Hub](../assimilation/index.md), [Renovations Ch. 8](../migrations/08_adopting_legacy_schemas.md), and [Porting Existing Apps](../guide/porting-existing-apps.md).

---

## Schema Onboarding & Assimilation

### `AdoptionImpactWarning` {#AdoptionImpactWarning}

<!-- dorm:sig pgdorm.migrate:AdoptionImpactWarning -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionImpactWarning:
    object_kind: str
    object_name: str
    table: str | None
    referenced_old: str
    detail: str
    definition: str | None = None
```
<!-- /dorm:sig -->

Warning when a planned rename/PK change impacts an unmanaged or dependent DB object.

### `AdoptionMap` {#AdoptionMap}

<!-- dorm:sig pgdorm.migrate:AdoptionMap -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionMap:
    tables: Mapping[str, TableMapping] = frozendict()
    ignore_tables: frozenset[str] = frozenset()
    drop_tables: frozenset[str] = frozenset()
    enum_types: Mapping[str, tuple[str, ...]] = frozendict()
```
<!-- /dorm:sig -->

Bijective source->target mapping guaranteeing exact table/column targeting.

### `AdoptionPlan` {#AdoptionPlan}

<!-- dorm:sig pgdorm.migrate:AdoptionPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionPlan:
    plan: MigrationPlan
    adoption: AdoptionMap
    impact_warnings: tuple[AdoptionImpactWarning, ...] = ()
    ignored_tables: frozenset[str] = frozenset()
    preserved_unmanaged_count: int = 0
```
<!-- /dorm:sig -->

Complete verified assimilation plan with compiled PostgreSQL steps and impact warnings.

### `AuditSeverity` {#AuditSeverity}

<!-- dorm:sig pgdorm.migrate:AuditSeverity -->
```python title="signature"
class AuditSeverity(IntEnum):
    INFO = 1
    UNMANAGED = 2
    MIGRATION_REQUIRED = 3
    BLOCKER = 4
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `CatalogExtras` {#CatalogExtras}

<!-- dorm:sig pgdorm.migrate:CatalogExtras -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CatalogExtras:
    views: tuple[ViewInfo, ...] = ()
    routines: tuple[RoutineInfo, ...] = ()
    triggers: tuple[TriggerInfo, ...] = ()
    pg_enums: Mapping[str, tuple[str, ...]] = frozendict()
    pg_domains: frozenset[str] = frozenset()
    pg_composites: frozenset[str] = frozenset()
    inherited_tables: tuple[tuple[str, str], ...] = ()
    foreign_tables: tuple[str, ...] = ()
    exclusion_constraints: tuple[ExclusionConstraintInfo, ...] = ()
    rls_policies: tuple[tuple[str, str], ...] = ()
    extensions: tuple[str, ...] = ()
    required_extensions: tuple[str, ...] = ()
    extension_owned_tables: tuple[tuple[str, str], ...] = ()
    cross_boundary_fks: tuple[CrossBoundaryFk, ...] = ()
    fk_metas: tuple[FkMetaInfo, ...] = ()
    serial_owned_columns: frozenset[tuple[str, str]] = frozenset()
    multidim_array_columns: frozenset[tuple[str, str]] = frozenset()
```
<!-- /dorm:sig -->

Read-only inventory of PG objects outside `SchemaSnapshot` tables.

### `ExclusionConstraintInfo` {#ExclusionConstraintInfo}

<!-- dorm:sig pgdorm.migrate:ExclusionConstraintInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExclusionConstraintInfo:
    table: str
    name: str
    definition: str
```
<!-- /dorm:sig -->

ExclusionConstraintInfo(*, table: str, name: str, definition: str)

### `ExternalPlanPhases` {#ExternalPlanPhases}

<!-- dorm:sig pgdorm.migrate:ExternalPlanPhases -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalPlanPhases:
    transactional_steps: tuple[MigrationStep, ...]
    post_commit_steps: tuple[MigrationStep, ...]
```
<!-- /dorm:sig -->

Split a `MigrationPlan` into atomic transactional steps and post-commit online steps.

### `ExternalSqlExecutor` {#ExternalSqlExecutor}

<!-- dorm:sig pgdorm.migrate:ExternalSqlExecutor -->
```python title="signature"
type ExternalSqlExecutor = Callable[[str], Awaitable[object]]
```
<!-- /dorm:sig -->

Type alias.

### `FkMetaInfo` {#FkMetaInfo}

<!-- dorm:sig pgdorm.migrate:FkMetaInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FkMetaInfo:
    table: str
    name: str
    on_update: str | None = None
    deferrable: bool = False
```
<!-- /dorm:sig -->

FkMetaInfo(*, table: str, name: str, on_update: str | None = None, deferrable: bool = False)

### `OnboardingFinding` {#OnboardingFinding}

<!-- dorm:sig pgdorm.migrate:OnboardingFinding -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingFinding:
    code: str
    severity: AuditSeverity
    category: RuleCategory
    object_kind: str
    object_name: str
    table: str | None
    message: str
    suggestion: str
    auto_fixable: bool
    doc_anchor: str
```
<!-- /dorm:sig -->

OnboardingFinding(*, code: str, severity: pgdorm.migrate._assimilate._rules.AuditSeverity, category: RuleCategory, object_kind: str, object_name: str, table: str | None, message: str, suggestion: str, auto_fixable: bool, doc_anchor: str)

### `OnboardingReport` {#OnboardingReport}

<!-- dorm:sig pgdorm.migrate:OnboardingReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingReport:
    schema: str
    snapshot: SchemaSnapshot
    extras: CatalogExtras
    findings: tuple[OnboardingFinding, ...]
    type_table_candidates: tuple[TypeTableCandidate, ...]
    workflow_steps: tuple[OnboardingWorkflowStep, ...]
    ignored_tables: frozenset[str] = frozenset()
```
<!-- /dorm:sig -->

Structured readiness checklist and agentic gap report for an existing PG schema.

### `OnboardingRule` {#OnboardingRule}

<!-- dorm:sig pgdorm.migrate:OnboardingRule -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingRule:
    code: str
    category: RuleCategory
    severity: AuditSeverity
    support_status: SupportStatus
    title: str
    summary: str
    action: str
    auto_fixable: bool
    doc_anchor: str
```
<!-- /dorm:sig -->

Single-source-of-truth compatibility rule shared by `audit_schema()` and docsgen.

### `OnboardingWorkflowStep` {#OnboardingWorkflowStep}

<!-- dorm:sig pgdorm.migrate:OnboardingWorkflowStep -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingWorkflowStep:
    phase: OnboardingPhase
    order: int
    summary: str
    detail: str
```
<!-- /dorm:sig -->

OnboardingWorkflowStep(*, phase: Literal['pre_ddl', 'ddl', 'post_ddl', 'post_commit'], order: int, summary: str, detail: str)

### `PkStrategy` {#PkStrategy}

<!-- dorm:sig pgdorm.typing:PkStrategy -->
```python title="signature"
class PkStrategy(StrEnum):
    RENAME = "rename"
    ADD_SURROGATE = "add_surrogate"
    KEEP = "keep"
```
<!-- /dorm:sig -->

Primary-key assimilation strategy (`pgm.enums.PkStrategy`).

### `RoutineInfo` {#RoutineInfo}

<!-- dorm:sig pgdorm.migrate:RoutineInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RoutineInfo:
    name: str
    kind: RoutineKind
    identity_args: str = ""
    source: str = ""
    definition: str | None = None
```
<!-- /dorm:sig -->

Stored function, procedure, aggregate, or window routine discovered during schema auditing.

### `RuleCategory` {#RuleCategory}

<!-- dorm:sig pgdorm.typing:RuleCategory -->
```python title="signature"
class RuleCategory(StrEnum):
    NAMING = "naming"
    PRIMARY_KEY = "primary_key"
    TYPE_TABLE = "type_table"
    TYPES = "types"
    CONSTRAINTS = "constraints"
    INDEXES = "indexes"
    UNMANAGED = "unmanaged"
    UNSUPPORTED = "unsupported"
```
<!-- /dorm:sig -->

Onboarding audit rule category (`pgm.enums.RuleCategory`).

### `ScaffoldMode` {#ScaffoldMode}

<!-- dorm:sig pgdorm.typing:ScaffoldMode -->
```python title="signature"
class ScaffoldMode(StrEnum):
    ASSIMILATE = "assimilate"
```
<!-- /dorm:sig -->

Model scaffolding mode (`pgm.enums.ScaffoldMode`).

### `ScaffoldResult` {#ScaffoldResult}

<!-- dorm:sig pgdorm.migrate:ScaffoldResult -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldResult:
    code: str
    adoption_map: AdoptionMap
    table_names: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    recovered_objects: tuple[Path, ...] = ()
```
<!-- /dorm:sig -->

Generated compliant `pgdorm` models and paired `AdoptionMap`.

### `SupportStatus` {#SupportStatus}

<!-- dorm:sig pgdorm.typing:SupportStatus -->
```python title="signature"
class SupportStatus(StrEnum):
    SUPPORTED = "supported"
    MIGRATABLE = "migratable"
    UNMANAGED = "unmanaged"
    UNSUPPORTED = "unsupported"
```
<!-- /dorm:sig -->

Onboarding rule support classification (`pgm.enums.SupportStatus`).

### `SurrogatePkType` {#SurrogatePkType}

<!-- dorm:sig pgdorm.typing:SurrogatePkType -->
```python title="signature"
class SurrogatePkType(StrEnum):
    BIGINT = "bigint"
    UUIDV7 = "uuidv7"
```
<!-- /dorm:sig -->

Surrogate primary-key column type (`pgm.enums.SurrogatePkType`).

### `TableMapping` {#TableMapping}

<!-- dorm:sig pgdorm.migrate:TableMapping -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TableMapping:
    target: str
    columns: Mapping[str, str] = frozendict()
    as_type_table: bool = False
    pk_strategy: PkStrategy = PkStrategy.RENAME
    migrate_serial_to_identity: bool = False
    migrate_serial_to: ServerDefault | None = None
    migrate_uuid_to_uuidv7: bool = False
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT
```
<!-- /dorm:sig -->

Explicit assimilation rule mapping one existing table to its `pgdorm` target shape.

### `TriggerInfo` {#TriggerInfo}

<!-- dorm:sig pgdorm.migrate:TriggerInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerInfo:
    name: str
    table: str
    function_name: str
    definition: str | None = None
```
<!-- /dorm:sig -->

TriggerInfo(*, name: str, table: str, function_name: str, definition: str | None = None)

### `TypeTableCandidate` {#TypeTableCandidate}

<!-- dorm:sig pgdorm.migrate:TypeTableCandidate -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TypeTableCandidate:
    table: str
    pk_column: str
    pk_pg_type: str
    code_column: str
    code_pg_type: str
    referencing_tables: tuple[str, ...]
    confidence: Confidence
    reason: str
```
<!-- /dorm:sig -->

TypeTableCandidate(*, table: str, pk_column: str, pk_pg_type: str, code_column: str, code_pg_type: str, referencing_tables: tuple[str, ...], confidence: Literal['high', 'medium'], reason: str)

### `ViewInfo` {#ViewInfo}

<!-- dorm:sig pgdorm.migrate:ViewInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ViewInfo:
    name: str
    materialized: bool = False
    depends_on_tables: tuple[str, ...] = ()
    definition: str | None = None
```
<!-- /dorm:sig -->

ViewInfo(*, name: str, materialized: bool = False, depends_on_tables: tuple[str, ...] = (), definition: str | None = None)

### `analyze_onboarding` {#analyze_onboarding}

<!-- dorm:sig pgdorm.migrate:analyze_onboarding -->
```python title="signature"
def analyze_onboarding(
    snapshot: SchemaSnapshot,
    extras: CatalogExtras | None = None,
    *,
    ignore_tables: frozenset[str] = frozenset(),
) -> OnboardingReport: ...
```
<!-- /dorm:sig -->

Pure analyzer producing a deterministic readiness checklist & agentic gap report.

### `assimilate_column_name` {#assimilate_column_name}

<!-- dorm:sig pgdorm.migrate:assimilate_column_name -->
```python title="signature"
def assimilate_column_name(raw: str) -> str: ...
```
<!-- /dorm:sig -->

Compute a compliant `snake_case` Python identifier for a column.

### `assimilate_table_name` {#assimilate_table_name}

<!-- dorm:sig pgdorm.migrate:assimilate_table_name -->
```python title="signature"
def assimilate_table_name(raw: str, *, as_type_table: bool = False) -> str: ...
```
<!-- /dorm:sig -->

Compute a compliant singular `snake_case` target table name for full assimilation.

### `audit_schema` {#audit_schema}

<!-- dorm:sig pgdorm.migrate:audit_schema -->
```python title="signature"
async def audit_schema(
    conn: Pool | Transaction,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    include_definitions: bool = True,
) -> OnboardingReport: ...
```
<!-- /dorm:sig -->

Inspect a live PostgreSQL schema and return a full assimilation readiness report.

### `build_adoption_ops` {#build_adoption_ops}

<!-- dorm:sig pgdorm.migrate:build_adoption_ops -->
```python title="signature"
def build_adoption_ops(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    allow_unmapped_drops: bool = False,
) -> tuple[MigrationOp, ...]: ...
```
<!-- /dorm:sig -->

Validate `adoption`, emit cycle-safe renames + PK assimilation, and diff remaining gaps.

### `detect_rename_impacts` {#detect_rename_impacts}

<!-- dorm:sig pgdorm.migrate:detect_rename_impacts -->
```python title="signature"
def detect_rename_impacts(
    adoption: AdoptionMap,
    live: SchemaSnapshot,
    extras: CatalogExtras,
    *,
    desired: SchemaSnapshot | None = None,
) -> tuple[AdoptionImpactWarning, ...]: ...
```
<!-- /dorm:sig -->

Identify views, triggers, routines, CHECKs, and FKs affected by planned renames.

### `execute_plan_tx` {#execute_plan_tx}

<!-- dorm:sig pgdorm.migrate:execute_plan_tx -->
```python title="signature"
async def execute_plan_tx(plan: MigrationPlan, execute_sql: ExternalSqlExecutor) -> int: ...
```
<!-- /dorm:sig -->

Feed compiled transactional DDL steps into a caller's external TX (e.g. `psycopg3`).

### `finalize_external` {#finalize_external}

<!-- dorm:sig pgdorm.migrate:finalize_external -->
```python title="signature"
async def finalize_external(
    pool: Pool,
    plan: MigrationPlan,
    *,
    tables: Sequence[AnyTable],
    schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    lease_seconds: int = 300,
) -> MigrationRecord: ...
```
<!-- /dorm:sig -->

Run post-commit online steps (`CONCURRENTLY`/`VALIDATE`) and record ledger state.

### `introspect_catalog_extras` {#introspect_catalog_extras}

<!-- dorm:sig pgdorm.migrate:introspect_catalog_extras -->
```python title="signature"
async def introspect_catalog_extras(
    conn: Pool | Transaction, schema: str, *, include_definitions: bool = True
) -> CatalogExtras: ...
```
<!-- /dorm:sig -->

Read-only pipelined inspection of views, routines, triggers, enums, and blockers.

### `plan_adoption` {#plan_adoption}

<!-- dorm:sig pgdorm.migrate:plan_adoption -->
```python title="signature"
async def plan_adoption(
    pool: Pool,
    tables: Sequence[AnyTable],
    *,
    adoption: AdoptionMap,
    schema: str | None = None,
    title: str = "adopt",
    online: bool = True,
    allow_unmapped_drops: bool = False,
) -> AdoptionPlan: ...
```
<!-- /dorm:sig -->

Introspect live catalog, validate `adoption`, and compile an assimilation plan.

### `render_phased_sql` {#render_phased_sql}

<!-- dorm:sig pgdorm.migrate:render_phased_sql -->
```python title="signature"
def render_phased_sql(adoption_plan: AdoptionPlan) -> str: ...
```
<!-- /dorm:sig -->

Render a reviewable 4-phase SQL blueprint for DBAs and AI agents.

### `scaffold_from_db` {#scaffold_from_db}

<!-- dorm:sig pgdorm.migrate:scaffold_from_db -->
```python title="signature"
async def scaffold_from_db(
    pool: Pool,
    *,
    schema: str | None = None,
    adoption: AdoptionMap | None = None,
    type_tables: frozenset[str] = frozenset(),
    ignore_tables: frozenset[str] = frozenset(),
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
    assimilate_enums: bool = False,
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT,
    emit_app: bool = True,
    migrations_dir: Path | str | None = None,
) -> ScaffoldResult: ...
```
<!-- /dorm:sig -->

Introspect live PostgreSQL and scaffold assimilated `pgdorm` models plus an `AdoptionMap`.

### `scaffold_models` {#scaffold_models}

<!-- dorm:sig pgdorm.migrate:scaffold_models -->
```python title="signature"
def scaffold_models(
    snapshot: SchemaSnapshot,
    *,
    adoption: AdoptionMap | None = None,
    type_table_rows: Mapping[str, Sequence[tuple[str, str]]] = {},
    enum_types: Mapping[str, Sequence[str]] = frozendict(),
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
    emit_app: bool = True,
    required_extensions: Sequence[str] = (),
) -> ScaffoldResult: ...
```
<!-- /dorm:sig -->

Generate `pg.Table` / `pg.TypeTable` code from a schema snapshot.

### `singularize_ident` {#singularize_ident}

<!-- dorm:sig pgdorm.migrate:singularize_ident -->
```python title="signature"
def singularize_ident(snake: str) -> str: ...
```
<!-- /dorm:sig -->

Deterministically singularize the trailing token of a snake_case identifier.

### `snake_to_pascal` {#snake_to_pascal}

<!-- dorm:sig pgdorm.migrate:snake_to_pascal -->
```python title="signature"
def snake_to_pascal(name: str) -> str: ...
```
<!-- /dorm:sig -->

Convert a `snake_case` table identifier to a PascalCase Python class name.

### `split_plan_phases` {#split_plan_phases}

<!-- dorm:sig pgdorm.migrate:split_plan_phases -->
```python title="signature"
def split_plan_phases(plan: MigrationPlan) -> ExternalPlanPhases: ...
```
<!-- /dorm:sig -->

Partition `plan.steps` into atomic TX DDL and autocommit/online post-commit steps.

### `suggest_adoption_map` {#suggest_adoption_map}

<!-- dorm:sig pgdorm.migrate:suggest_adoption_map -->
```python title="signature"
def suggest_adoption_map(
    snapshot: SchemaSnapshot,
    *,
    candidates: Sequence[TypeTableCandidate] = (),
    type_tables: frozenset[str] = frozenset(),
    promote_type_tables: bool = False,
    ignore_tables: frozenset[str] = frozenset(),
    enum_types: Mapping[str, Sequence[str]] = frozendict(),
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT,
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
) -> AdoptionMap: ...
```
<!-- /dorm:sig -->

Propose an `AdoptionMap` that normalizes names and primary keys (`assimilate`).

### `sync_identity_from_max` {#sync_identity_from_max}

<!-- dorm:sig pgdorm.migrate:sync_identity_from_max -->
```python title="signature"
async def sync_identity_from_max(
    conn: Pool | Transaction,
    table: AnyTable,
    column: str,
    *,
    schema: str | None = None,
) -> int: ...
```
<!-- /dorm:sig -->

Compute `max(column) + 1` via typed ORM and emit `ALTER COLUMN ... RESTART WITH`.

### `validate_adoption_map` {#validate_adoption_map}

<!-- dorm:sig pgdorm.migrate:validate_adoption_map -->
```python title="signature"
def validate_adoption_map(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    allow_unmapped_drops: bool = False,
) -> None: ...
```
<!-- /dorm:sig -->

Strictly verify bijection, live existence, and zero-implicit-drop invariants.

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Operations](migrations-ops.md) | [CLI Reference →](cli.md) |
<!-- /dorm:nav -->
