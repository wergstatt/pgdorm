# Migrations & Assimilation Reference

Complete API reference for all 172 public exports of `pgdorm.migrate` — online PostgreSQL schema migrations, catalog introspection, AST diffing, lock-timeout guards, and legacy schema assimilation.

For conceptual walkthroughs and operational playbooks, see **[The Renovations — Migrations Story](../migrations/index.md)** (8 live-verified chapters), [Online Migrations (Launch Day)](../story/19_online_migrations.md), [Schema Assimilation](../assimilation/index.md), and [Library Authors](../guide/library-authors.md).

## Execution & Lifecycle

### `apply_ddl` {#apply_ddl}

<!-- dorm:sig pgdorm.migrate:apply_ddl -->
```python title="signature"
async def apply_ddl(
    conn: Pool | Transaction,
    *ops: MigrationOp,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan: ...
```
<!-- /dorm:sig -->

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `baseline_schema` {#baseline_schema}

<!-- dorm:sig pgdorm.migrate:baseline_schema -->
```python title="signature"
async def baseline_schema(
    pool: Pool,
    tables: Sequence[type[Table]] = (),
    *,
    schema: str | None = None,
    version: str = "0000_baseline",
    name: str = "baseline",
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord: ...
```
<!-- /dorm:sig -->

Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`.

### `check_drift` {#check_drift}

<!-- dorm:sig pgdorm.migrate:check_drift -->
```python title="signature"
async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    tables: Sequence[type[Table]] = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport: ...
```
<!-- /dorm:sig -->

Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state.

### `cli_main` {#cli_main}

<!-- dorm:sig pgdorm.migrate:cli_main -->
```python title="signature"
def main(argv: Sequence[str] | None = None) -> int: ...
```
<!-- /dorm:sig -->

Public `cli_main` export from `pgdorm.migrate`.

### `ensure_pgdorm_schema` {#ensure_pgdorm_schema}

<!-- dorm:sig pgdorm.migrate:ensure_pgdorm_schema -->
```python title="signature"
async def ensure_pgdorm_schema(pool: Pool) -> None: ...
```
<!-- /dorm:sig -->

Self-hosted bootstrap & self-migration of the internal `_pgdorm` schema.

### `execute_step` {#execute_step}

<!-- dorm:sig pgdorm.migrate:execute_step -->
```python title="signature"
async def execute_step(conn: Pool | Transaction, step: MigrationStep) -> None: ...
```
<!-- /dorm:sig -->

Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python).

### `migration_events` {#migration_events}

<!-- dorm:sig pgdorm.migrate:migration_events -->
```python title="signature"
async def migration_events(
    pool: Pool,
    *,
    schema: str | None = None,
    migration_id: int | None = None,
) -> list[MigrationEventRecord]: ...
```
<!-- /dorm:sig -->

Return `_pgdorm.migration_event` rows as hydrated `MigrationEventRecord`s.

### `migration_history` {#migration_history}

<!-- dorm:sig pgdorm.migrate:migration_history -->
```python title="signature"
async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]: ...
```
<!-- /dorm:sig -->

Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s.

### `migration_steps` {#migration_steps}

<!-- dorm:sig pgdorm.migrate:migration_steps -->
```python title="signature"
async def migration_steps(
    pool: Pool,
    *,
    schema: str | None = None,
    migration_id: int | None = None,
) -> list[MigrationStepRecord]: ...
```
<!-- /dorm:sig -->

Return `_pgdorm.migration_step` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

<!-- dorm:sig pgdorm.migrate:plan_migration -->
```python title="signature"
async def plan_migration(
    pool: Pool,
    tables: Sequence[type[Table]],
    *,
    schema: str | None = None,
    name: str = "sync",
    version: str | None = None,
    online: bool = True,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationPlan: ...
```
<!-- /dorm:sig -->

Dry-run diff of `tables` against live `pg_catalog` and compile online steps.

### `run_cli` {#run_cli}

<!-- dorm:sig pgdorm.migrate:run_cli -->
```python title="signature"
async def run_cli(argv: Sequence[str]) -> int: ...
```
<!-- /dorm:sig -->

Public `run_cli` export from `pgdorm.migrate`.

### `sync_schema` {#sync_schema}

<!-- dorm:sig pgdorm.migrate:sync_schema -->
```python title="signature"
async def sync_schema(
    pool: Pool,
    tables: Sequence[type[Table]],
    *,
    schema: str | None = None,
    name: str = "sync",
    version: str | None = None,
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    allow_drift: bool = False,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord | None: ...
```
<!-- /dorm:sig -->

Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration` record.

### `upgrade_schema` {#upgrade_schema}

<!-- dorm:sig pgdorm.migrate:upgrade_schema -->
```python title="signature"
async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    tables: Sequence[type[Table]] = (),
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    verify_checksums: bool = True,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> list[MigrationRecord]: ...
```
<!-- /dorm:sig -->

Mode B: apply ordered `pgm.Migration` values with checksum & baseline verification.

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
    version: str = "plan",
    name: str = "adhoc",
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

## Migration Operations (`MigrationOp`)

### `AddCheck` {#AddCheck}

<!-- dorm:sig pgdorm.migrate:AddCheck -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck(_TableOp):
    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot
```
<!-- /dorm:sig -->

AddCheck(*, table: str, check: pgdorm.migrate._catalog._models.CheckSnapshot)

### `AddColumn` {#AddColumn}

<!-- dorm:sig pgdorm.migrate:AddColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn(_TableOp):
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot
```
<!-- /dorm:sig -->

AddColumn(*, table: str, column: pgdorm.migrate._catalog._models.ColumnSnapshot)

### `AddColumnIdentity` {#AddColumnIdentity}

<!-- dorm:sig pgdorm.migrate:AddColumnIdentity -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity(_TableOp):
    op_kind: ClassVar[str] = "add_column_identity"
    table: str
    column: str
```
<!-- /dorm:sig -->

AddColumnIdentity(*, table: str, column: str)

### `AddForeignKey` {#AddForeignKey}

<!-- dorm:sig pgdorm.migrate:AddForeignKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey(_TableOp):
    op_kind: ClassVar[str] = "add_foreign_key"
    table: str
    fk: FkSnapshot
```
<!-- /dorm:sig -->

AddForeignKey(*, table: str, fk: pgdorm.migrate._catalog._models.FkSnapshot)

### `AddPrimaryKey` {#AddPrimaryKey}

<!-- dorm:sig pgdorm.migrate:AddPrimaryKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey(_TableOp):
    op_kind: ClassVar[str] = "add_primary_key"
    table: str
    name: str
    columns: tuple[str, ...]
```
<!-- /dorm:sig -->

AddPrimaryKey(*, table: str, name: str, columns: tuple[str, ...])

### `AddTemporalConstraint` {#AddTemporalConstraint}

<!-- dorm:sig pgdorm.migrate:AddTemporalConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint(_TableOp):
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot
```
<!-- /dorm:sig -->

AddTemporalConstraint(*, table: str, temporal: pgdorm.migrate._catalog._models.TemporalSnapshot)

### `AddUnique` {#AddUnique}

<!-- dorm:sig pgdorm.migrate:AddUnique -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique(_TableOp):
    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    transactional_only: bool = False
```
<!-- /dorm:sig -->

AddUnique(*, table: str, unique: pgdorm.migrate._catalog._models.UniqueSnapshot, transactional_only: bool = False)

### `AlterColumnExpression` {#AlterColumnExpression}

<!-- dorm:sig pgdorm.migrate:AlterColumnExpression -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnExpression(_TableOp):
    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    old_expr: str | None = None
    new_expr: str
    stored: bool = False
```
<!-- /dorm:sig -->

AlterColumnExpression(*, table: str, column: str, old_expr: str | None = None, new_expr: str, stored: bool = False)

### `AlterColumnType` {#AlterColumnType}

<!-- dorm:sig pgdorm.migrate:AlterColumnType -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType(_TableOp):
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None
```
<!-- /dorm:sig -->

AlterColumnType(*, table: str, column: str, old_type: str | None = None, new_type: str, using_sql: str | None = None)

### `AnalyzeTable` {#AnalyzeTable}

<!-- dorm:sig pgdorm.migrate:AnalyzeTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: str
```
<!-- /dorm:sig -->

AnalyzeTable(*, table: str)

### `CreateIndex` {#CreateIndex}

<!-- dorm:sig pgdorm.migrate:CreateIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex(_TableOp):
    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    partitioned: bool = False
```
<!-- /dorm:sig -->

CreateIndex(*, table: str, index: pgdorm.migrate._catalog._models.IndexSnapshot, partitioned: bool = False)

### `CreatePolicy` {#CreatePolicy}

<!-- dorm:sig pgdorm.migrate:CreatePolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy(_TableOp):
    op_kind: ClassVar[str] = "create_policy"
    table: str
    name: str
    using_sql: str
    with_check_sql: str | None = None
```
<!-- /dorm:sig -->

CreatePolicy(*, table: str, name: str, using_sql: str, with_check_sql: str | None = None)

### `CreateExtension` {#CreateExtension}

<!-- dorm:sig pgdorm.migrate:CreateExtension -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension(_BaseOp):
    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = EXTENSION_SCHEMA
```
<!-- /dorm:sig -->

Installs a database-wide extension the schema needs, with `CREATE EXTENSION IF NOT EXISTS ... WITH SCHEMA "public"`. You rarely write it yourself: `snapshot_from_tables()` records the extensions your models need (today `btree_gist`, for `WITHOUT OVERLAPS` keys that include a scalar column), and `diff_snapshots()` plans this op ahead of the tables that depend on it. `pool.create_all()` installs the same extensions. pgdorm never drops an extension, because other schemas in the database may rely on it; `check_drift()` reports a required extension that has gone missing.

### `CreateSchema` {#CreateSchema}

<!-- dorm:sig pgdorm.migrate:CreateSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema(_BaseOp):
    op_kind: ClassVar[str] = "create_schema"
    schema: str
    if_not_exists: bool = True
```
<!-- /dorm:sig -->

CreateSchema(*, schema: str, if_not_exists: bool = True)

### `CreateTable` {#CreateTable}

<!-- dorm:sig pgdorm.migrate:CreateTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable(_BaseOp):
    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()
```
<!-- /dorm:sig -->

CreateTable(*, table: pgdorm.migrate._catalog._models.TableSnapshot, defer_fks: tuple[str, ...] = ())

### `DropColumn` {#DropColumn}

<!-- dorm:sig pgdorm.migrate:DropColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn(_TableOp):
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropColumn(*, table: str, column: str)

### `DropColumnDefault` {#DropColumnDefault}

<!-- dorm:sig pgdorm.migrate:DropColumnDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault(_TableOp):
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropColumnDefault(*, table: str, column: str)

### `DropColumnIdentity` {#DropColumnIdentity}

<!-- dorm:sig pgdorm.migrate:DropColumnIdentity -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnIdentity(_TableOp):
    op_kind: ClassVar[str] = "drop_column_identity"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropColumnIdentity(*, table: str, column: str)

### `DropConstraint` {#DropConstraint}

<!-- dorm:sig pgdorm.migrate:DropConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint(_TableOp):
    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN
```
<!-- /dorm:sig -->

DropConstraint(*, table: str, name: str, constraint_kind: Literal['fk', 'pk', 'unique', 'check', 'temporal', 'unknown'] = 'unknown')

### `DropIndex` {#DropIndex}

<!-- dorm:sig pgdorm.migrate:DropIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex(_TableOp):
    op_kind: ClassVar[str] = "drop_index"
    table: str
    name: str
    partitioned: bool = False
```
<!-- /dorm:sig -->

DropIndex(*, table: str, name: str, partitioned: bool = False)

### `DropNotNull` {#DropNotNull}

<!-- dorm:sig pgdorm.migrate:DropNotNull -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull(_TableOp):
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropNotNull(*, table: str, column: str)

### `DropSchema` {#DropSchema}

<!-- dorm:sig pgdorm.migrate:DropSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema(_BaseOp):
    op_kind: ClassVar[str] = "drop_schema"
    schema: str
    if_exists: bool = True
    cascade: bool = False
```
<!-- /dorm:sig -->

DropSchema(*, schema: str, if_exists: bool = True, cascade: bool = False)

### `DropTable` {#DropTable}

<!-- dorm:sig pgdorm.migrate:DropTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable(_TableOp):
    op_kind: ClassVar[str] = "drop_table"
    table: str
    cascade: bool = False
```
<!-- /dorm:sig -->

DropTable(*, table: str, cascade: bool = False)

### `EnableRls` {#EnableRls}

<!-- dorm:sig pgdorm.migrate:EnableRls -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls(_TableOp):
    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = True
```
<!-- /dorm:sig -->

EnableRls(*, table: str, force: bool = True)

### `GrantSchema` {#GrantSchema}

<!-- dorm:sig pgdorm.migrate:GrantSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema(_BaseOp):
    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    scope: GrantScope = GrantScope.SCHEMA_USAGE
```
<!-- /dorm:sig -->

GrantSchema(*, schema: str, role: str, scope: GrantScopeName = 'schema_usage')

### `GrantScope` {#GrantScope}

<!-- dorm:sig pgdorm.typing:GrantScope -->
```python title="signature"
class GrantScope(StrEnum):
    SCHEMA_USAGE = "schema_usage"
    ALL_TABLES = "all_tables"
    ALL_SEQUENCES = "all_sequences"
```
<!-- /dorm:sig -->

Schema grant scope accepted by `grant_schema(...)` (`pgm.enums.GrantScope`).

### `Migration` {#Migration}

<!-- dorm:sig pgdorm.migrate:Migration -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    version: str
    name: str
    ops: tuple[MigrationOp, ...]
```
<!-- /dorm:sig -->

Pure immutable migration value (no subclassing ceremony required).

### `MigrationApp` {#MigrationApp}

<!-- dorm:sig pgdorm.migrate:MigrationApp -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    tables: tuple[type[Table], ...]
    migrations: tuple[Migration, ...] = ()
    schema: str = "public"
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
```
<!-- /dorm:sig -->

Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`.

### `MigrationOp` {#MigrationOp}

<!-- dorm:sig pgdorm.migrate:MigrationOp -->
```python title="signature"
type MigrationOp = (
    CreateExtension
    | CreateSchema
    | DropSchema
    | CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | AddColumnIdentity
    | DropColumnIdentity
    | AddTemporalConstraint
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
    | AddForeignKey
    | AddCheck
    | AddUnique
    | AddPrimaryKey
    | RestartIdentity
    | DropConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | SyncTypeTable
    | AnalyzeTable
    | EnableRls
    | CreatePolicy
    | GrantSchema
    | RunPython
)
```
<!-- /dorm:sig -->

Type alias.

### `MigrationPlan` {#MigrationPlan}

<!-- dorm:sig pgdorm.migrate:MigrationPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    name: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: str
    target_snapshot: SchemaSnapshot | None = None
```
<!-- /dorm:sig -->

MigrationPlan(*, version: str, name: str, ops: tuple[pgdorm.migrate._plan._ops.MigrationOp, ...], steps: tuple[pgdorm.migrate._catalog._models.MigrationStep, ...], hazards: tuple[pgdorm.migrate._catalog._models.MigrationHazard, ...], checksum: str, target_snapshot: pgdorm.migrate._catalog._models.SchemaSnapshot | None = None)

### `RenameColumn` {#RenameColumn}

<!-- dorm:sig pgdorm.migrate:RenameColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn(_TableOp):
    op_kind: ClassVar[str] = "rename_column"
    table: str
    old_name: str
    new_name: str
```
<!-- /dorm:sig -->

RenameColumn(*, table: str, old_name: str, new_name: str)

### `RenameTable` {#RenameTable}

<!-- dorm:sig pgdorm.migrate:RenameTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable(_BaseOp):
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
```
<!-- /dorm:sig -->

RenameTable(*, old_name: str, new_name: str)

### `RestartIdentity` {#RestartIdentity}

<!-- dorm:sig pgdorm.migrate:RestartIdentity -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity(_TableOp):
    op_kind: ClassVar[str] = "restart_identity"
    table: str
    column: str
    start_with: int
```
<!-- /dorm:sig -->

RestartIdentity(*, table: str, column: str, start_with: int)

### `RunPython` {#RunPython}

<!-- dorm:sig pgdorm.migrate:RunPython -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None
```
<!-- /dorm:sig -->

RunPython(*, name: str, fn: collections.abc.Callable[[pgdorm.runtime._executors.Transaction], collections.abc.Awaitable[None]], target_table: str | None = None)

### `SetColumnDefault` {#SetColumnDefault}

<!-- dorm:sig pgdorm.migrate:SetColumnDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault(_TableOp):
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str
```
<!-- /dorm:sig -->

SetColumnDefault(*, table: str, column: str, default_sql: str)

### `SetNotNull` {#SetNotNull}

<!-- dorm:sig pgdorm.migrate:SetNotNull -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull(_TableOp):
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None
```
<!-- /dorm:sig -->

SetNotNull(*, table: str, column: str, constraint_name: str | None = None)

### `SyncTypeTable` {#SyncTypeTable}

<!-- dorm:sig pgdorm.migrate:SyncTypeTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable(_TableOp):
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
```
<!-- /dorm:sig -->

SyncTypeTable(*, table: str, pk_column: str, pk_pg_type: str, seeds: tuple[tuple[str, str], ...])

### `ValidateConstraint` {#ValidateConstraint}

<!-- dorm:sig pgdorm.migrate:ValidateConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint(_TableOp):
    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str
```
<!-- /dorm:sig -->

ValidateConstraint(*, table: str, name: str)

### `add_check` {#add_check}

<!-- dorm:sig pgdorm.migrate:add_check -->
```python title="signature"
def add_check(
    table: type[Table] | str, predicate: Expr[bool], *, name: str | None = None
) -> AddCheck: ...
```
<!-- /dorm:sig -->

Public `add_check` export from `pgdorm.migrate`.

### `add_column` {#add_column}

<!-- dorm:sig pgdorm.migrate:add_column -->
```python title="signature"
def add_column(col: ColBase) -> AddColumn: ...
```
<!-- /dorm:sig -->

Build an `AddColumn` op directly from a typed `Table.col` descriptor.

### `add_primary_key` {#add_primary_key}

<!-- dorm:sig pgdorm.migrate:add_primary_key -->
```python title="signature"
def add_primary_key(
    table: type[Table] | str, *columns: ColBase | str, name: str | None = None
) -> AddPrimaryKey: ...
```
<!-- /dorm:sig -->

Public `add_primary_key` export from `pgdorm.migrate`.

### `add_unique` {#add_unique}

<!-- dorm:sig pgdorm.migrate:add_unique -->
```python title="signature"
def add_unique(
    table: type[Table] | str, *columns: ColBase | str, name: str | None = None
) -> AddUnique: ...
```
<!-- /dorm:sig -->

Public `add_unique` export from `pgdorm.migrate`.

### `analyze_table` {#analyze_table}

<!-- dorm:sig pgdorm.migrate:analyze_table -->
```python title="signature"
def analyze_table(table: type[Table] | str) -> AnalyzeTable: ...
```
<!-- /dorm:sig -->

Public `analyze_table` export from `pgdorm.migrate`.

### `create_index` {#create_index}

<!-- dorm:sig pgdorm.migrate:create_index -->
```python title="signature"
def create_index(
    table: type[Table] | str,
    *columns: ColBase | str,
    name: str | None = None,
    unique: bool = False,
    where: Expr[bool] | None = None,
) -> CreateIndex: ...
```
<!-- /dorm:sig -->

Public `create_index` export from `pgdorm.migrate`.

### `create_policy` {#create_policy}

<!-- dorm:sig pgdorm.migrate:create_policy -->
```python title="signature"
def create_policy(
    table: type[Table] | str,
    *,
    name: str,
    using: Expr[bool],
    with_check: Expr[bool] | None = None,
) -> CreatePolicy: ...
```
<!-- /dorm:sig -->

Public `create_policy` export from `pgdorm.migrate`.

### `create_schema` {#create_schema}

<!-- dorm:sig pgdorm.migrate:create_schema -->
```python title="signature"
def create_schema(schema: str, *, if_not_exists: bool = True) -> CreateSchema: ...
```
<!-- /dorm:sig -->

Public `create_schema` export from `pgdorm.migrate`.

### `drop_column` {#drop_column}

<!-- dorm:sig pgdorm.migrate:drop_column -->
```python title="signature"
def drop_column(table: type[Table] | str, column: ColBase | str) -> DropColumn: ...
```
<!-- /dorm:sig -->

Public `drop_column` export from `pgdorm.migrate`.

### `drop_not_null` {#drop_not_null}

<!-- dorm:sig pgdorm.migrate:drop_not_null -->
```python title="signature"
def drop_not_null(col: ColBase) -> DropNotNull: ...
```
<!-- /dorm:sig -->

Public `drop_not_null` export from `pgdorm.migrate`.

### `drop_schema` {#drop_schema}

<!-- dorm:sig pgdorm.migrate:drop_schema -->
```python title="signature"
def drop_schema(schema: str, *, if_exists: bool = True, cascade: bool = False) -> DropSchema: ...
```
<!-- /dorm:sig -->

Public `drop_schema` export from `pgdorm.migrate`.

### `enable_rls` {#enable_rls}

<!-- dorm:sig pgdorm.migrate:enable_rls -->
```python title="signature"
def enable_rls(table: type[Table] | str, *, force: bool = True) -> EnableRls: ...
```
<!-- /dorm:sig -->

Public `enable_rls` export from `pgdorm.migrate`.

### `grant_schema` {#grant_schema}

<!-- dorm:sig pgdorm.migrate:grant_schema -->
```python title="signature"
def grant_schema(
    schema: str, *, role: str, scope: GrantScope = GrantScope.SCHEMA_USAGE
) -> GrantSchema: ...
```
<!-- /dorm:sig -->

Public `grant_schema` export from `pgdorm.migrate`.

### `rename_column` {#rename_column}

<!-- dorm:sig pgdorm.migrate:rename_column -->
```python title="signature"
def rename_column(
    table: type[Table] | str, *, old: ColBase | str, new: ColBase | str
) -> RenameColumn: ...
```
<!-- /dorm:sig -->

Public `rename_column` export from `pgdorm.migrate`.

### `rename_table` {#rename_table}

<!-- dorm:sig pgdorm.migrate:rename_table -->
```python title="signature"
def rename_table(*, old: type[Table] | str, new: type[Table] | str) -> RenameTable: ...
```
<!-- /dorm:sig -->

Public `rename_table` export from `pgdorm.migrate`.

### `restart_identity` {#restart_identity}

<!-- dorm:sig pgdorm.migrate:restart_identity -->
```python title="signature"
def restart_identity(
    table: type[Table] | str, column: ColBase | str, *, start_with: int
) -> RestartIdentity: ...
```
<!-- /dorm:sig -->

Public `restart_identity` export from `pgdorm.migrate`.

### `set_not_null` {#set_not_null}

<!-- dorm:sig pgdorm.migrate:set_not_null -->
```python title="signature"
def set_not_null(col: ColBase, *, constraint_name: str | None = None) -> SetNotNull: ...
```
<!-- /dorm:sig -->

Public `set_not_null` export from `pgdorm.migrate`.

### `sync_type_table` {#sync_type_table}

<!-- dorm:sig pgdorm.migrate:sync_type_table -->
```python title="signature"
def sync_type_table(table: type[Table]) -> SyncTypeTable: ...
```
<!-- /dorm:sig -->

Public `sync_type_table` export from `pgdorm.migrate`.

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
    BIND = "bind"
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
    tables: Sequence[type[Table]],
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
    tables: Sequence[type[Table]],
    *,
    adoption: AdoptionMap,
    schema: str | None = None,
    version: str | None = None,
    name: str = "adopt",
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
) -> ScaffoldResult: ...
```
<!-- /dorm:sig -->

Introspect live PostgreSQL and scaffold `pgdorm` models (`assimilate` or `bind`).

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
    ignore_tables: frozenset[str] = frozenset(),
    enum_types: Mapping[str, Sequence[str]] = frozendict(),
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT,
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
) -> AdoptionMap: ...
```
<!-- /dorm:sig -->

Propose an `AdoptionMap` (`assimilate` normalizes names/PKs; `bind` keeps live schema).

### `sync_identity_from_max` {#sync_identity_from_max}

<!-- dorm:sig pgdorm.migrate:sync_identity_from_max -->
```python title="signature"
async def sync_identity_from_max(
    conn: Pool | Transaction,
    table: type[Table],
    column: str,
    *,
    schema: str | None = None,
) -> int: ...
```
<!-- /dorm:sig -->

Compute `MAX(column) + 1` via typed ORM and emit `ALTER COLUMN ... RESTART WITH`.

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

## Migration Ledger & Constants

### `HazardLevelType` {#HazardLevelType}

<!-- dorm:sig pgdorm.migrate:HazardLevelType -->
```python title="signature"
class HazardLevelType(TypeTable, schema=PGDORM_SCHEMA, enum=HazardLevel):
    hazard_level_type_id: Col[HazardLevel] = pk()
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `LockModeType` {#LockModeType}

<!-- dorm:sig pgdorm.migrate:LockModeType -->
```python title="signature"
class LockModeType(TypeTable, schema=PGDORM_SCHEMA, enum=LockMode):
    lock_mode_type_id: Col[LockMode] = pk()
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationEventRecord` {#MigrationEventRecord}

<!-- dorm:sig pgdorm.migrate:MigrationEventRecord -->
```python title="signature"
MigrationEventRecord = MigrationEvent
```
<!-- /dorm:sig -->

Immutable append-only migration audit event in `_pgdorm.migration_event`.

### `MigrationEventType` {#MigrationEventType}

<!-- dorm:sig pgdorm.migrate:MigrationEventType -->
```python title="signature"
class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA, enum=MigrationEventTypeEnum):
    migration_event_type_id: Col[MigrationEventTypeEnum] = pk()
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationMode` {#MigrationMode}

<!-- dorm:sig pgdorm.migrate:MigrationMode -->
```python title="signature"
MigrationMode = MigrationModeType
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationRecord` {#MigrationRecord}

<!-- dorm:sig pgdorm.migrate:MigrationRecord -->
```python title="signature"
MigrationRecord = Migration
```
<!-- /dorm:sig -->

Persisted migration execution record in `_pgdorm.migration`.

### `MigrationStatus` {#MigrationStatus}

<!-- dorm:sig pgdorm.migrate:MigrationStatus -->
```python title="signature"
MigrationStatus = MigrationStatusType
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationStepRecord` {#MigrationStepRecord}

<!-- dorm:sig pgdorm.migrate:MigrationStepRecord -->
```python title="signature"
MigrationStepRecord = MigrationStep
```
<!-- /dorm:sig -->

Persisted per-step DDL/Python execution row in `_pgdorm.migration_step`.

## Migration Exceptions

### `AdoptionTargetError` {#AdoptionTargetError}

<!-- dorm:sig pgdorm.migrate:AdoptionTargetError -->
```python title="signature"
class AdoptionTargetError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `ChecksumMismatchError` {#ChecksumMismatchError}

<!-- dorm:sig pgdorm.migrate:ChecksumMismatchError -->
```python title="signature"
class ChecksumMismatchError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `DriftError` {#DriftError}

<!-- dorm:sig pgdorm.migrate:DriftError -->
```python title="signature"
class DriftError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `HistoryDivergenceError` {#HistoryDivergenceError}

<!-- dorm:sig pgdorm.migrate:HistoryDivergenceError -->
```python title="signature"
class HistoryDivergenceError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `MigrationError` {#MigrationError}

<!-- dorm:sig pgdorm.migrate:MigrationError -->
```python title="signature"
class MigrationError(PgdormError, RuntimeError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `MigrationLockError` {#MigrationLockError}

<!-- dorm:sig pgdorm.migrate:MigrationLockError -->
```python title="signature"
class MigrationLockError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `UnsafeMigrationError` {#UnsafeMigrationError}

<!-- dorm:sig pgdorm.migrate:UnsafeMigrationError -->
```python title="signature"
class UnsafeMigrationError(MigrationError): ...
```
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

---

## Migration Enums (`pgdorm.migrate.enums`)

Strict `StrEnum` option namespaces exposed as `pgm.enums.*` and re-exported as types from `pgdorm.typing`.

### `enums` {#enums}

<!-- dorm:sig pgdorm.migrate:enums -->
```python title="signature"
import pgdorm.migrate.enums as enums
```
<!-- /dorm:sig -->

Submodule namespace holding all migration `StrEnum` option types (`pgm.enums.*`).

### `AdoptOutputFormat` {#AdoptOutputFormat}

<!-- dorm:sig pgdorm.typing:AdoptOutputFormat -->
```python title="signature"
class AdoptOutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    SQL = "sql"
```
<!-- /dorm:sig -->

CLI output format for `adopt-plan` (`TEXT`, `JSON`, `SQL`).

### `Confidence` {#Confidence}

<!-- dorm:sig pgdorm.typing:Confidence -->
```python title="signature"
class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
```
<!-- /dorm:sig -->

Heuristic confidence level for detected `TypeTable` candidates (`HIGH`, `MEDIUM`).

### `ConstraintKind` {#ConstraintKind}

<!-- dorm:sig pgdorm.typing:ConstraintKind -->
```python title="signature"
class ConstraintKind(StrEnum):
    FK = "fk"
    PK = "pk"
    UNIQUE = "unique"
    CHECK = "check"
    TEMPORAL = "temporal"
    UNKNOWN = "unknown"
```
<!-- /dorm:sig -->

Constraint classification accepted by `DropConstraint` (`FK`, `PK`, `UNIQUE`, `CHECK`, `TEMPORAL`, `UNKNOWN`).

### `DependencyState` {#DependencyState}

<!-- dorm:sig pgdorm.typing:DependencyState -->
```python title="signature"
class DependencyState(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
```
<!-- /dorm:sig -->

Dependency graph edge target state (`PRESENT`, `ABSENT`).

### `OnboardingPhase` {#OnboardingPhase}

<!-- dorm:sig pgdorm.typing:OnboardingPhase -->
```python title="signature"
class OnboardingPhase(StrEnum):
    PRE_DDL = "pre_ddl"
    DDL = "ddl"
    POST_DDL = "post_ddl"
    POST_COMMIT = "post_commit"
```
<!-- /dorm:sig -->

Assimilation workflow phase (`PRE_DDL`, `DDL`, `POST_DDL`, `POST_COMMIT`).

### `RoutineKind` {#RoutineKind}

<!-- dorm:sig pgdorm.typing:RoutineKind -->
```python title="signature"
class RoutineKind(StrEnum):
    FUNCTION = "function"
    PROCEDURE = "procedure"
    AGGREGATE = "aggregate"
    WINDOW = "window"
```
<!-- /dorm:sig -->

PostgreSQL routine kind from `pg_proc.prokind` (`FUNCTION`, `PROCEDURE`, `AGGREGATE`, `WINDOW`).

## Legacy Brownfield Expression Escape Hatches

Emitted by `scaffold_models()` only when an existing database `CHECK`, partial index `WHERE`, or `GENERATED ALWAYS AS (...)` expression cannot be represented as a typed `pg.Expr`.

### `legacy_check` {#legacy_check}

<!-- dorm:sig pgdorm.migrate:legacy_check -->
```python title="signature"
def legacy_check(expr_sql: str) -> Check: ...
```
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL `CHECK` expression inside `@classmethod def __constraints__(cls)`.

### `legacy_where` {#legacy_where}

<!-- dorm:sig pgdorm.migrate:legacy_where -->
```python title="signature"
def legacy_where(expr_sql: str) -> LegacyWhere: ...
```
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL partial-index `WHERE` predicate for `pg.Index(..., where=pgm.legacy_where(...))`.

### `legacy_generated` {#legacy_generated}

<!-- dorm:sig pgdorm.migrate:legacy_generated -->
```python title="signature"
def legacy_generated[T: PgValue](col: Col[T], expr_sql: str) -> Generated: ...
```
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL `GENERATED ALWAYS AS (...)` expression inside `@classmethod def __generated__(cls)`.
