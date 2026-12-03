# Migrations: Snapshots, Diff & Introspection

Schema snapshots, `pg_catalog` introspection models, structural diffing, drift detection, and lock/hazard analysis. See [Renovations Ch. 1 — Blueprints & Sync](../migrations/01_blueprints_and_sync.md) and [Chapter 19](../story/19_online_migrations.md).

---

## Planning, Drift & Snapshots

### `LEGACY_MIGRATION_TABLES` {#LEGACY_MIGRATION_TABLES}

<!-- dorm:sig pgdorm.migrate:LEGACY_MIGRATION_TABLES -->
```python title="signature"
LEGACY_MIGRATION_TABLES: frozenset[str] = frozenset(
    {
        "alembic_version",
        "ar_internal_metadata",
        "django_migrations",
        "flyway_schema_history",
        "knex_migrations",
        "knex_migrations_lock",
        "_prisma_migrations",
        "schema_migrations",
        "spatial_ref_sys",
    }
)
```
<!-- /dorm:sig -->

Build an immutable unordered collection of unique elements.

### `ONBOARDING_RULES` {#ONBOARDING_RULES}

<!-- dorm:sig pgdorm.migrate:ONBOARDING_RULES -->
```python title="signature"
ONBOARDING_RULES: tuple[OnboardingRule, ...] = (
    OnboardingRule(
        code="TABLE_NAME_NON_SNAKE",
        category=RuleCategory.NAMING,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.MIGRATABLE,
        title="Non-snake_case or mixed-case table name",
        summary="Table name is not snake_case (`mode='bind'` requires singular snake_case).",
        action="Use `mode='assimilate'` so AdoptionMap renames it, or exclude via `ignore_tables`.",
        auto_fixable=True,
        doc_anchor="table-naming",
    ),
    OnboardingRule(
        code="TABLE_NAME_BUILTIN_COLLISION",
        category=RuleCategory.NAMING,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.MIGRATABLE,
        title="Table class name collides with a Python builtin",
        summary="PascalCase model name shadows a Python builtin (e.g. `ImportError`).",
        action="Use `mode='assimilate'` to map to `<name>_record`, or exclude via `ignore_tables`.",
        auto_fixable=True,
        doc_anchor="table-naming",
    ),
    OnboardingRule(
        code="TABLE_NAME_PLURAL",
        category=RuleCategory.NAMING,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Plural table name",
        summary="Table name appears plural (`users`, `order_items`); pgdorm models are singular.",
        action="Rename table to singular snake_case via AdoptionMap.",
        auto_fixable=True,
        doc_anchor="table-naming",
    ),
    OnboardingRule(
        code="TABLE_NAME_RESERVED",
        category=RuleCategory.NAMING,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Python keyword or reserved identifier",
        summary="Table or column name collides with a Python keyword (`class`, `from`, `type`).",
        action="Rename table or column to a valid Python identifier via AdoptionMap.",
        auto_fixable=True,
        doc_anchor="table-naming",
    ),
    OnboardingRule(
        code="NON_TYPE_TABLE_ENDS_WITH_TYPE",
        category=RuleCategory.NAMING,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Regular entity table ending in `_type`",
        summary="The `_type` suffix is strictly reserved for `pg.TypeTable` enum lookup tables.",
        action="Either promote to `pg.TypeTable` or rename the entity table (e.g. `*_kind`).",
        auto_fixable=True,
        doc_anchor="type-table-namespace",
    ),
    OnboardingRule(
        code="PK_NAME_MISMATCH",
        category=RuleCategory.PRIMARY_KEY,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Primary key not named `<table_name>_id`",
        summary="Permanent tables declare `<table_name>_id` so joins auto-emit `JOIN ... USING`.",
        action="Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
        auto_fixable=True,
        doc_anchor="primary-keys-and-serials",
    ),
    OnboardingRule(
        code="PK_COMPOSITE",
        category=RuleCategory.PRIMARY_KEY,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Composite primary key on permanent table",
        summary="Junction/entity tables use a surrogate `<table_name>_id` PK + `pg.Unique(...)`.",
        action="Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
        auto_fixable=True,
        doc_anchor="primary-keys-and-serials",
    ),
    OnboardingRule(
        code="PK_MISSING",
        category=RuleCategory.PRIMARY_KEY,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Table has no primary key",
        summary="Permanent tables require a `<table_name>_id` primary key.",
        action="Add `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY`.",
        auto_fixable=True,
        doc_anchor="primary-keys-and-serials",
    ),
    OnboardingRule(
        code="SERIAL_COLUMN",
        category=RuleCategory.PRIMARY_KEY,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.SUPPORTED,
        title="Legacy SERIAL / sequence `nextval(...)` default",
        summary="SERIAL PKs auto-upgrade to `pg.identity()` (or `server_managed=True` in bind).",
        action="Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
        auto_fixable=True,
        doc_anchor="primary-keys-and-serials",
    ),
    OnboardingRule(
        code="TYPE_TABLE_CANDIDATE",
        category=RuleCategory.TYPE_TABLE,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.MIGRATABLE,
        title="Lookup table candidate for `pg.TypeTable`",
        summary="Referenced table has an int/UUID PK and unique short text column.",
        action="Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
        auto_fixable=True,
        doc_anchor="type-table-namespace",
    ),
    OnboardingRule(
        code="PG_NATIVE_ENUM",
        category=RuleCategory.TYPES,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.MIGRATABLE,
        title="PostgreSQL native `CREATE TYPE ... AS ENUM`",
        summary="Zero-DDL Bind binds PG enums via `CustomType` (no `CREATE TYPE` DDL).",
        action="Use `mode='assimilate'` to migrate PG enums into seeded `IntEnum` `pg.TypeTable`s.",
        auto_fixable=True,
        doc_anchor="column-types",
    ),
    OnboardingRule(
        code="CUSTOM_OR_EXTENSION_TYPE",
        category=RuleCategory.TYPES,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.SUPPORTED,
        title="Extension, domain, or custom column type",
        summary="Types like `citext`, `ltree`, `vector`, or PG domains bind via `pg.CustomType`.",
        action="Scaffold emits `Annotated[str, pg.CustomType(pg_type=...)]` for review.",
        auto_fixable=False,
        doc_anchor="column-types",
    ),
    OnboardingRule(
        code="TIMESTAMP_WITHOUT_TZ",
        category=RuleCategory.TYPES,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.SUPPORTED,
        title="`TIMESTAMP WITHOUT TIME ZONE` column",
        summary="Supported natively via `pg.Timestamp` (plain `datetime` maps to `TIMESTAMPTZ`).",
        action="Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
        auto_fixable=False,
        doc_anchor="column-types",
    ),
    OnboardingRule(
        code="UNINDEXED_FK",
        category=RuleCategory.INDEXES,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Foreign key missing a leftmost-prefix B-tree index",
        summary="pgdorm enforces indexed FKs (`auto_index=True`) to avoid parent-delete seq scans.",
        action="Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
        auto_fixable=True,
        doc_anchor="constraints-and-indexes",
    ),
    OnboardingRule(
        code="UNVALIDATED_CONSTRAINT",
        category=RuleCategory.CONSTRAINTS,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Unvalidated `NOT VALID` constraint",
        summary="An existing CHECK, FK, or NOT NULL constraint is marked `NOT VALID` in PG.",
        action="Assimilation schedules online `VALIDATE CONSTRAINT` under SHARE UPDATE EXCLUSIVE.",
        auto_fixable=True,
        doc_anchor="constraints-and-indexes",
    ),
    OnboardingRule(
        code="INVALID_INDEX",
        category=RuleCategory.INDEXES,
        severity=AuditSeverity.MIGRATION_REQUIRED,
        support_status=SupportStatus.MIGRATABLE,
        title="Invalid leftover index (`indisvalid = false`)",
        summary="Likely left behind by an interrupted `CREATE INDEX CONCURRENTLY`.",
        action="Assimilation drops the invalid index concurrently before rebuilding.",
        auto_fixable=True,
        doc_anchor="constraints-and-indexes",
    ),
    OnboardingRule(
        code="FK_ON_UPDATE_ACTION",
        category=RuleCategory.CONSTRAINTS,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.UNMANAGED,
        title="Foreign key with non-default `ON UPDATE` action",
        summary="pgdorm models `ON DELETE` actions; `ON UPDATE` clauses are not currently modeled.",
        action="Matched by signature; review if PK updates rely on `ON UPDATE CASCADE`.",
        auto_fixable=False,
        doc_anchor="constraints-and-indexes",
    ),
    OnboardingRule(
        code="DEFERRABLE_CONSTRAINT",
        category=RuleCategory.CONSTRAINTS,
        severity=AuditSeverity.INFO,
        support_status=SupportStatus.UNMANAGED,
        title="Deferrable constraint (`DEFERRABLE`)",
        summary="Constraint deferrability attributes are not modeled on `pg.Table`.",
        action="Existing constraint is preserved when untouched; recreate manually if altered.",
        auto_fixable=False,
        doc_anchor="constraints-and-indexes",
    ),
    OnboardingRule(
        code="FUNCTION_OR_PROC_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Functions and stored procedures (`pg_proc`)",
        summary="Stored routines are intentionally excluded from `pgdorm.migrate` versioning.",
        action="Preserved untouched; review any routine referencing renamed tables or columns.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="TRIGGER_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="User triggers (`pg_trigger`)",
        summary="Triggers are intentionally left unmanaged by `pgdorm.migrate`.",
        action="Preserved untouched; verify trigger function bodies after table/column renames.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="VIEW_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Views and materialized views",
        summary="Views are left unmanaged; column renames or type changes may require recreating.",
        action="Use the external-TX bridge (`psycopg3`) to recreate impacted views atomically.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="UNMANAGED_INDEX_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Non-B-tree (GIN/GiST/BRIN/Hash), expression, or `INCLUDE` index",
        summary="Recorded in `TableSnapshot.unmanaged_indexes` and never dropped by diffing.",
        action="Preserved automatically; verify expression predicates if columns are renamed.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="RLS_POLICY_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Existing Row-Level Security policies",
        summary="Existing RLS policies are preserved untouched during schema diffing.",
        action="Review policy expressions if referenced columns are renamed.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="EXTENSION_PRESENT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Installed PostgreSQL extension",
        summary="Extension installed inside the app schema; DROP SCHEMA ... CASCADE removes it.",
        action="pgdorm creates the extensions its models need (btree_gist) in `public`.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="LEGACY_MIGRATION_TABLE",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Third-party migration ledger table",
        summary="Detected legacy tool ledger (`alembic_version`, `django_migrations`, etc.).",
        action="Auto-added to `ignore_tables` so `pgdorm.migrate` leaves it untouched.",
        auto_fixable=True,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="PG_TABLE_INHERITANCE",
        category=RuleCategory.UNSUPPORTED,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.UNSUPPORTED,
        title="PostgreSQL classical `INHERITS` table inheritance",
        summary="Classical `INHERITS` is unsupported; pgdorm uses STI/CTI or partitioning.",
        action="Flatten or convert to declarative partitioning / CTI before assimilating.",
        auto_fixable=False,
        doc_anchor="unsupported-blockers",
    ),
    OnboardingRule(
        code="FOREIGN_TABLE_PRESENT",
        category=RuleCategory.UNSUPPORTED,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.UNSUPPORTED,
        title="Foreign table (`FDW` / `relkind = 'f'`)",
        summary="Foreign Data Wrapper tables cannot be migrated by `pgdorm.migrate`.",
        action="Exclude via `--ignore-table` or access via a separate `read_only=True` model.",
        auto_fixable=False,
        doc_anchor="unsupported-blockers",
    ),
    OnboardingRule(
        code="EXCLUSION_CONSTRAINT",
        category=RuleCategory.UNMANAGED,
        severity=AuditSeverity.UNMANAGED,
        support_status=SupportStatus.UNMANAGED,
        title="Exclusion constraint (`EXCLUDE USING ...`)",
        summary="Arbitrary `EXCLUDE USING` constraints are preserved untouched during diffing.",
        action="Preserved automatically; replace overlaps with `WITHOUT OVERLAPS` if desired.",
        auto_fixable=False,
        doc_anchor="unmanaged-objects",
    ),
    OnboardingRule(
        code="COMPOSITE_COLUMN_TYPE",
        category=RuleCategory.UNSUPPORTED,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.UNSUPPORTED,
        title="User-defined composite column type",
        summary="Columns using custom `CREATE TYPE ... AS (...)` row types are not supported.",
        action="Normalize into columns or `JSONB` before assimilating.",
        auto_fixable=False,
        doc_anchor="unsupported-blockers",
    ),
    OnboardingRule(
        code="MULTIDIM_ARRAY_TYPE",
        category=RuleCategory.UNSUPPORTED,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.UNSUPPORTED,
        title="Multi-dimensional PostgreSQL array column",
        summary="pgdorm binary array codecs support 1-D arrays (`T[]`), not `T[][]`.",
        action="Store nested arrays as `JSONB` or normalize into a child table.",
        auto_fixable=False,
        doc_anchor="unsupported-blockers",
    ),
    OnboardingRule(
        code="RESERVED_SCHEMA_PGDORM",
        category=RuleCategory.UNSUPPORTED,
        severity=AuditSeverity.BLOCKER,
        support_status=SupportStatus.UNSUPPORTED,
        title="Reserved `_pgdorm` schema",
        summary="The `_pgdorm` schema is reserved exclusively for pgdorm's internal ledger.",
        action="Move user tables into another schema (e.g. `public` or `app`).",
        auto_fixable=False,
        doc_anchor="unsupported-blockers",
    ),
)
```
<!-- /dorm:sig -->

Built-in immutable sequence.

### `OperationDependency` {#OperationDependency}

<!-- dorm:sig pgdorm.migrate:OperationDependency -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    kind: str
    schema: str
    table: str
    name: str
    state: DependencyState
```
<!-- /dorm:sig -->

Typed resource state produced or required by a `MigrationOp`.

### `PGDORM_LEDGER_TABLES` {#PGDORM_LEDGER_TABLES}

<!-- dorm:sig pgdorm.migrate:PGDORM_LEDGER_TABLES -->
```python title="signature"
PGDORM_LEDGER_TABLES: tuple[type[Table], ...] = (
    MigrationModeType,
    MigrationStatusType,
    MigrationEventType,
    HazardLevelType,
    LockModeType,
    Migration,
    MigrationStep,
    MigrationEvent,
)
```
<!-- /dorm:sig -->

Built-in immutable sequence.

### `PGDORM_SCHEMA` {#PGDORM_SCHEMA}

<!-- dorm:sig pgdorm.migrate:PGDORM_SCHEMA -->
```python title="signature"
PGDORM_SCHEMA = "_pgdorm"
```
<!-- /dorm:sig -->

str(object='') -> str

### `RULE_BY_CODE` {#RULE_BY_CODE}

<!-- dorm:sig pgdorm.migrate:RULE_BY_CODE -->
```python title="signature"
RULE_BY_CODE: frozendict[str, OnboardingRule] = frozendict({r.code: r for r in ONBOARDING_RULES})
```
<!-- /dorm:sig -->

frozendict() -> new empty immutable dictionary

### `apply_op` {#apply_op}

<!-- dorm:sig pgdorm.migrate:apply_op -->
```python title="signature"
def apply_op(snapshot: SchemaSnapshot, op: MigrationOp) -> SchemaSnapshot: ...
```
<!-- /dorm:sig -->

Pure in-memory schema replay applying one `MigrationOp` with strict preconditions (`JQ2`).

### `apply_ops` {#apply_ops}

<!-- dorm:sig pgdorm.migrate:apply_ops -->
```python title="signature"
def apply_ops(snapshot: SchemaSnapshot, ops: Sequence[MigrationOp]) -> SchemaSnapshot: ...
```
<!-- /dorm:sig -->

Apply an ordered sequence of `MigrationOp`s to `snapshot` in memory.

### `compile_plan` {#compile_plan}

<!-- dorm:sig pgdorm.migrate:compile_plan -->
```python title="signature"
def compile_plan(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    version: str | None = None,
    title: str = "plan",
    online: bool = True,
    target_snapshot: SchemaSnapshot | None = None,
    current_snapshot: SchemaSnapshot | None = None,
) -> MigrationPlan: ...
```
<!-- /dorm:sig -->

Compile typed `MigrationOp`s into online lock-safe `MigrationStep`s + hazards.

### `detect_drift` {#detect_drift}

<!-- dorm:sig pgdorm.migrate:detect_drift -->
```python title="signature"
def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport: ...
```
<!-- /dorm:sig -->

Public `detect_drift` export from `pgdorm.migrate`.

### `detect_potential_renames` {#detect_potential_renames}

<!-- dorm:sig pgdorm.migrate:detect_potential_renames -->
```python title="signature"
def detect_potential_renames(
    current: SchemaSnapshot, desired: SchemaSnapshot
) -> tuple[tuple[str, str, str], ...]: ...
```
<!-- /dorm:sig -->

Return `(table, old_col, new_col)` hints where a dropped & added column share PG type.

### `diff_snapshots` {#diff_snapshots}

<!-- dorm:sig pgdorm.migrate:diff_snapshots -->
```python title="signature"
def diff_snapshots(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
) -> tuple[MigrationOp, ...]: ...
```
<!-- /dorm:sig -->

Compute ordered declarative `MigrationOp`s transforming `current` into `desired`.

### `order_ops_by_dependencies` {#order_ops_by_dependencies}

<!-- dorm:sig pgdorm.migrate:order_ops_by_dependencies -->
```python title="signature"
def order_ops_by_dependencies(
    ops: Sequence[MigrationOp],
    *,
    schema: str,
    current: SchemaSnapshot | None = None,
) -> list[MigrationOp]: ...
```
<!-- /dorm:sig -->

Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`).

### `render_python_migration` {#render_python_migration}

<!-- dorm:sig pgdorm.migrate:render_python_migration -->
```python title="signature"
def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str: ...
```
<!-- /dorm:sig -->

Render a self-contained, type-check-clean `pgm.Migration` data value from `plan`.

---

## Catalog Introspection Models

### `CheckSnapshot` {#CheckSnapshot}

<!-- dorm:sig pgdorm.migrate:CheckSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot:
    name: str
    expr_sql: str
    validated: bool = True
```
<!-- /dorm:sig -->

CheckSnapshot(*, name: str, expr_sql: str, validated: bool = True)

### `ColumnSnapshot` {#ColumnSnapshot}

<!-- dorm:sig pgdorm.migrate:ColumnSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot:
    name: str
    pg_type: str
    nullable: bool = False
    not_null_constraint: str | None = None
    not_null_validated: bool = True
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    server_managed: bool = False
```
<!-- /dorm:sig -->

ColumnSnapshot(*, name: str, pg_type: str, nullable: bool = False, not_null_constraint: str | None = None, not_null_validated: bool = True, primary_key: bool = False, identity: bool = False, default_sql: str | None = None, generated_expr: str | None = None, generated_stored: bool = False)

### `DriftItem` {#DriftItem}

<!-- dorm:sig pgdorm.migrate:DriftItem -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str
    detail: str
```
<!-- /dorm:sig -->

DriftItem(*, kind: str, table: str, detail: str)

### `DriftReport` {#DriftReport}

<!-- dorm:sig pgdorm.migrate:DriftReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...]
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()
```
<!-- /dorm:sig -->

DriftReport(*, schema: str, items: tuple[pgdorm.migrate._catalog._models.DriftItem, ...], invalid_indexes: tuple[tuple[str, str], ...] = (), unvalidated_constraints: tuple[tuple[str, str], ...] = ())

### `FkSnapshot` {#FkSnapshot}

<!-- dorm:sig pgdorm.migrate:FkSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot:
    name: str
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    validated: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
```
<!-- /dorm:sig -->

FkSnapshot(*, name: str, columns: tuple[str, ...], ref_schema: str | None = None, ref_table: str, ref_columns: tuple[str, ...], on_delete: str | None = None, validated: bool = True, deferrable: bool = False, initially_deferred: bool = False)

### `HazardLevel` {#HazardLevel}

<!-- dorm:sig pgdorm.migrate:HazardLevel -->
```python title="signature"
class HazardLevel(IntEnum):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `IndexSnapshot` {#IndexSnapshot}

<!-- dorm:sig pgdorm.migrate:IndexSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot:
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[str, ...] = ()
    unique: bool = False
    where_sql: str | None = None
    valid: bool = True
```
<!-- /dorm:sig -->

IndexSnapshot(*, name: str, columns: tuple[str, ...], column_orders: tuple[str, ...] = (), unique: bool = False, where_sql: str | None = None, valid: bool = True)

### `LockMode` {#LockMode}

<!-- dorm:sig pgdorm.migrate:LockMode -->
```python title="signature"
class LockMode(IntEnum):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `MigrationEventTypeEnum` {#MigrationEventTypeEnum}

<!-- dorm:sig pgdorm.migrate:MigrationEventTypeEnum -->
```python title="signature"
class MigrationEventTypeEnum(IntEnum):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    ROLLBACK = 5
    BASELINE = 6
    DRIFT = 7
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `MigrationHazard` {#MigrationHazard}

<!-- dorm:sig pgdorm.migrate:MigrationHazard -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    table: str | None = None
    message: str
    suggestion: str | None = None
```
<!-- /dorm:sig -->

MigrationHazard(*, level: pgdorm.migrate._catalog._models.HazardLevel, code: str, table: str | None = None, message: str, suggestion: str | None = None)

### `MigrationModeEnum` {#MigrationModeEnum}

<!-- dorm:sig pgdorm.migrate:MigrationModeEnum -->
```python title="signature"
class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `MigrationStatusEnum` {#MigrationStatusEnum}

<!-- dorm:sig pgdorm.migrate:MigrationStatusEnum -->
```python title="signature"
class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3
    ROLLED_BACK = 4
```
<!-- /dorm:sig -->

Enum where members are also (and must be) ints

### `MigrationStep` {#MigrationStep}

<!-- dorm:sig pgdorm.migrate:MigrationStep -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    action: StepAction
    description: str
    op_kind: str
    target_table: str | None = None
    transactional: bool = True
    separate_tx: bool = False
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    retry_on_lock_timeout: bool = False
```
<!-- /dorm:sig -->

MigrationStep(*, action: StepAction, description: str, op_kind: str, target_table: str | None = None, transactional: bool = True, separate_tx: bool = False, lock_mode: pgdorm.migrate._catalog._models.LockMode = <LockMode.NONE: 1>, hazard_level: pgdorm.migrate._catalog._models.HazardLevel = <HazardLevel.SAFE: 1>, retry_on_lock_timeout: bool = False)

### `PartitionSnapshot` {#PartitionSnapshot}

<!-- dorm:sig pgdorm.migrate:PartitionSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: str
    columns: tuple[str, ...]
```
<!-- /dorm:sig -->

PartitionSnapshot(*, strategy: str, columns: tuple[str, ...])

### `PgAttrdef` {#PgAttrdef}

<!-- dorm:sig pgdorm.migrate:PgAttrdef -->
```python title="signature"
class PgAttrdef(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    adrelid: Col[int] = fk(PgClass.oid)
    adnum: Col[Int2] = col()
    adbin: Col[str] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_attrdef`.

### `PgAttribute` {#PgAttribute}

<!-- dorm:sig pgdorm.migrate:PgAttribute -->
```python title="signature"
class PgAttribute(Table, schema="pg_catalog", read_only=True):
    attrelid: Col[int] = fk(PgClass.oid)
    attname: Col[str] = col()
    atttypid: Col[int] = col()
    atttypmod: Col[Int4] = col()
    attnum: Col[Int2] = col()
    attndims: Col[Int2] = col()
    attnotnull: Col[bool] = col()
    attisdropped: Col[bool] = col()
    attidentity: Col[str] = col()
    attgenerated: Col[str] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_attribute`.

### `PgClass` {#PgClass}

<!-- dorm:sig pgdorm.migrate:PgClass -->
```python title="signature"
class PgClass(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = fk(PgNamespace.oid)
    relkind: Col[str] = col()
    relispartition: Col[bool] = col()
    relam: Col[int] = fk(PgAm.oid)
    relrowsecurity: Col[bool] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_class`.

### `PgConstraint` {#PgConstraint}

<!-- dorm:sig pgdorm.migrate:PgConstraint -->
```python title="signature"
class PgConstraint(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    conname: Col[str] = col()
    conrelid: Col[int] = fk(PgClass.oid)
    confrelid: Col[int] = col()
    conparentid: Col[int] = col()
    contype: Col[str] = col()
    convalidated: Col[bool] = col()
    conindid: Col[int] = col()
    conkey: Col[list[Int2] | None] = col(default=None)
    confkey: Col[list[Int2] | None] = col(default=None)
    confdeltype: Col[str] = col()
    confupdtype: Col[str] = col()
    condeferrable: Col[bool] = col()
    condeferred: Col[bool] = col()
    confdelsetcols: Col[list[Int2] | None] = col(default=None)
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_constraint`.

### `PgExtension` {#PgExtension}

<!-- dorm:sig pgdorm.migrate:PgExtension -->
```python title="signature"
class PgExtension(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    extname: Col[str] = col()
    extnamespace: Col[int] = fk(PgNamespace.oid)
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_extension`.

### `PgIndex` {#PgIndex}

<!-- dorm:sig pgdorm.migrate:PgIndex -->
```python title="signature"
class PgIndex(Table, schema="pg_catalog", read_only=True):
    indexrelid: Col[int] = fk(PgClass.oid)
    indrelid: Col[int] = fk(PgClass.oid)
    indnatts: Col[Int2] = col()
    indnkeyatts: Col[Int2] = col()
    indisunique: Col[bool] = col()
    indisprimary: Col[bool] = col()
    indisvalid: Col[bool] = col()
    indkey: Col[list[Int2]] = col()
    indoption: Col[list[Int2]] = col()
    indpred: Col[str | None] = col(default=None)
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_index`.

### `PgIndexes` {#PgIndexes}

<!-- dorm:sig pgdorm.migrate:PgIndexes -->
```python title="signature"
class PgIndexes(Table, schema="pg_catalog", read_only=True):
    schemaname: Col[str] = col()
    tablename: Col[str] = col()
    indexname: Col[str] = col()
    indexdef: Col[str] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_indexes`.

### `PgNamespace` {#PgNamespace}

<!-- dorm:sig pgdorm.migrate:PgNamespace -->
```python title="signature"
class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_namespace`.

### `PgTables` {#PgTables}

<!-- dorm:sig pgdorm.migrate:PgTables -->
```python title="signature"
class PgTables(Table, schema="pg_catalog", read_only=True):
    schemaname: Col[str] = col()
    tablename: Col[str] = col()
    tableowner: Col[str] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_tables`.

### `PgType` {#PgType}

<!-- dorm:sig pgdorm.migrate:PgType -->
```python title="signature"
class PgType(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    typname: Col[str] = col()
    typnamespace: Col[int] = fk(PgNamespace.oid)
    typtype: Col[str] = col()
    typbasetype: Col[int] = col()
```
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_type`.

### `SchemaSnapshot` {#SchemaSnapshot}

<!-- dorm:sig pgdorm.migrate:SchemaSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]
    view_dependencies: tuple[ViewDependencySnapshot, ...] = ()
    extensions: tuple[str, ...] = ()
```
<!-- /dorm:sig -->

SchemaSnapshot(*, schema: str, tables: collections.abc.Mapping[str, pgdorm.migrate._catalog._models.TableSnapshot], view_dependencies: tuple[pgdorm.migrate._catalog._view_deps.ViewDependencySnapshot, ...] = ())

### `TableSnapshot` {#TableSnapshot}

<!-- dorm:sig pgdorm.migrate:TableSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot:
    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...]
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    unmanaged_indexes: tuple[UnmanagedIndexSnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()
```
<!-- /dorm:sig -->

TableSnapshot(*, name: str, schema: str | None = None, columns: tuple[pgdorm.migrate._catalog._models.ColumnSnapshot, ...], primary_key_columns: tuple[str, ...] = (), primary_key_name: str | None = None, foreign_keys: tuple[pgdorm.migrate._catalog._models.FkSnapshot, ...] = (), unique_constraints: tuple[pgdorm.migrate._catalog._models.UniqueSnapshot, ...] = (), checks: tuple[pgdorm.migrate._catalog._models.CheckSnapshot, ...] = (), temporal_constraints: tuple[pgdorm.migrate._catalog._models.TemporalSnapshot, ...] = (), indexes: tuple[pgdorm.migrate._catalog._models.IndexSnapshot, ...] = (), unmanaged_indexes: tuple[pgdorm.migrate._catalog._models.UnmanagedIndexSnapshot, ...] = (), preserved_constraints: tuple[str, ...] = (), partition_by: pgdorm.migrate._catalog._models.PartitionSnapshot | None = None, type_seeds: tuple[tuple[str, str], ...] = ())

### `TemporalSnapshot` {#TemporalSnapshot}

<!-- dorm:sig pgdorm.migrate:TemporalSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool
```
<!-- /dorm:sig -->

TemporalSnapshot(*, name: str, columns: tuple[str, ...], range_column: str, is_primary_key: bool)

### `UniqueSnapshot` {#UniqueSnapshot}

<!-- dorm:sig pgdorm.migrate:UniqueSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot:
    name: str
    columns: tuple[str, ...]
```
<!-- /dorm:sig -->

UniqueSnapshot(*, name: str, columns: tuple[str, ...])

### `UnmanagedIndexSnapshot` {#UnmanagedIndexSnapshot}

<!-- dorm:sig pgdorm.migrate:UnmanagedIndexSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot:
    name: str
    access_method: str
    indexdef: str
    reason: str
```
<!-- /dorm:sig -->

Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE).

### `canonicalize_snapshot_with_pg` {#canonicalize_snapshot_with_pg}

<!-- dorm:sig pgdorm.migrate:canonicalize_snapshot_with_pg -->
```python title="signature"
async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot: ...
```
<!-- /dorm:sig -->

Canonicalize CHECK/DEFAULT/generated expressions via PostgreSQL inside a rolled-back temp tx.

### `introspect_schema` {#introspect_schema}

<!-- dorm:sig pgdorm.migrate:introspect_schema -->
```python title="signature"
async def introspect_schema(
    conn: Pool | Transaction,
    schema: str,
    *,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type[Table]] = (),
) -> SchemaSnapshot: ...
```
<!-- /dorm:sig -->

Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries.

### `snapshot_from_tables` {#snapshot_from_tables}

<!-- dorm:sig pgdorm.migrate:snapshot_from_tables -->
```python title="signature"
def snapshot_from_tables(*tables: type[Table], schema: str) -> SchemaSnapshot: ...
```
<!-- /dorm:sig -->

Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection.

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Runner & Ledger](migrations-runner.md) | [Migrations: Operations →](migrations-ops.md) |
<!-- /dorm:nav -->
