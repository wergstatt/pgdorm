# Migrations: Runner, Ledger & Exceptions

Core execution lifecycle (`sync_schema`, `upgrade_schema`, `baseline_schema`), `_pgdm` ledger records, structured migration exceptions, and `pgdorm.migrate.enums`. See [Renovations Ch. 3 — Versioned Migrations](../migrations/03_versioned_migrations.md), [Chapter 19](../story/19_online_migrations.md), [Adopting Existing Databases](../assimilation/index.md), and sibling references: [Snapshots & Diff](migrations-snapshots-and-diff.md) and [Operations](migrations-ops.md).

---

## Execution & Lifecycle

### `apply_ddl` {#apply_ddl}

<!-- dorm:sig pgdorm.migrate:apply_ddl -->
```python title="signature"
async def apply_ddl(
    pool: Pool | Transaction,
    *ops: PlanOp,
    schema: str | None = None,
    online: bool = False,
) -> MigrationPlan: ...
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +1 more
<!-- /dorm:sig -->

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `backfill_batches` {#backfill_batches}

<!-- dorm:sig pgdorm.migrate:backfill_batches -->
```python title="signature"
async def backfill_batches(
    pool: Pool,
    table: type[Table],
    *,
    where: BoolPredicate | None,
    values: Mapping[object, object],
    batch_size: int = 5_000,
    lock_timeout: str = "500ms",
    max_batches: int | None = None,
) -> int: ...
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

Keyset-paginated, lock-timeout-guarded batched backfill helper safe inside `RunPython(atomic=False)` (retries `55P03` without skipping rows and renews the active migration lease).

### `MigrationPolicy` {#MigrationPolicy}

<!-- dorm:sig pgdorm.migrate:MigrationPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPolicy:
    online: bool = True
    verify_checksums: bool = True
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    allow_newer_migrations: bool = False
    schemas: tuple[str, ...] = ()
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    lock_policy: LockPolicy = field(default_factory=LockPolicy)
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +8 more
<!-- /dorm:sig -->

Shared execution policy (`schemas`, `online`, `lock_policy`, `ignore_tables`, `verify_checksums`, `allow_newer_migrations`) for `plan_migration`, `sync_schema`, and `upgrade_schema`.

### `baseline_schema` {#baseline_schema}

<!-- dorm:sig pgdorm.migrate:baseline_schema -->
```python title="signature"
async def baseline_schema(
    pool: Pool,
    tables: MigrationTablesArg = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    version: str | None = None,
    as_of: Migration | str | None = None,
    title: str = "baseline",
    policy: MigrationPolicy | None = None,
) -> MigrationRecord: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Adopt an existing schema (e.g. from `create_all()`) into `_pgdm.migration_record`. Enforces closed-world foreign-key closure across the managed `schemas=` boundary so unmanaged cross-schema FK targets fail loudly before recording a baseline. Returns a persisted `MigrationRecord` ledger row — **not** a code-defined `pgdm.Migration`. Do not pass the return value of `baseline_schema()` (or `sync_schema()`) into `MigrationApp(..., migrations=...)` or `upgrade_schema(..., migrations=...)`, both of which reject `MigrationRecord` entries with `TypeError`.

### `AdoptOptions` {#AdoptOptions}

<!-- dorm:sig pgdorm.migrate:AdoptOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptOptions:
    versions_dir: str | None = None
    version_table: str | None = None
    version_table_schema: str | None = None
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    as_of: Migration | str | None = None
    title: str | None = None
    render_initial: bool = False
    out_dir: str | None = None
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Configuration dataclass for `adopt_schema(...)` (ignore tables, title override, and adoption flags). See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `AdoptResult` {#AdoptResult}

<!-- dorm:sig pgdorm.migrate:AdoptResult -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptResult:
    source: str
    baseline_record: MigrationRecord
    legacy_records: tuple[LegacyMigrationRecord, ...] = ()
    rendered_path: str | None = None
    recommended_ignore_table: str = ""
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Result returned by `adopt_schema(...)`, containing the recorded baseline row, imported `LegacyMigrationRecord` provenance rows, and inferred ignore tables. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `adopted_history` {#adopted_history}

<!-- dorm:sig pgdorm.migrate:adopted_history -->
```python title="signature"
async def adopted_history(
    pool: ReadPool,
    *,
    schema: str | None = None,
) -> list[LegacyMigrationRecord]: ...
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Returns imported `LegacyMigrationRecord` provenance rows from `_pgdm.legacy_migration_record` for `schema=`. Accepts any `ReadPool`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `adopt_schema` {#adopt_schema}

<!-- dorm:sig pgdorm.migrate:adopt_schema -->
```python title="signature"
async def adopt_schema(
    pool: Pool,
    tables: MigrationTablesArg,
    *,
    source: str,
    schema: str | None = None,
    options: AdoptOptions | None = None,
) -> AdoptResult: ...
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Baseline an existing schema whose history lives in an external version table (`alembic_version` or `django_migrations`) and record imported provenance rows in `_pgdm.legacy_migration_record` alongside the new `_pgdm.migration_record` baseline row. Automatically adds the external version table to `ignore_tables` so subsequent `check_drift()` calls stay clean. Pass `versions_dir=` to parse full revision lineage graphs when adopting from an `alembic_version` directory. See [Adopting Existing Databases](../assimilation/index.md) and [Coming From Another ORM?](../guide/coming-from-other-orms.md).

### `check_drift` {#check_drift}

<!-- dorm:sig pgdorm.migrate:check_drift -->
```python title="signature"
async def check_drift(
    pool: ReadPool,
    *,
    tables: MigrationTablesArg = (),
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +4 more
<!-- /dorm:sig -->

Compare last `_pgdm.migration_record` snapshot against live `pg_catalog` state.

### `ensure_pgdorm_schema` {#ensure_pgdorm_schema}

<!-- dorm:sig pgdorm.migrate:ensure_pgdorm_schema -->
```python title="signature"
async def ensure_pgdorm_schema(pool: Pool) -> None: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +8 more
<!-- /dorm:sig -->

Self-hosted bootstrap & self-migration of the internal `_pgdm` schema.

The bootstrap stamps a fingerprint of the ledger layout into `_pgdm.ledger_layout`, and each pool remembers the stamp once it has seen it. After that, `ensure_pgdorm_schema` and the ledger reads (`migration_history`, …) cost no extra round trip. The first call on a new pool reads the stamp in 1 round trip. Only a missing or different stamp takes the locked introspect-and-diff path. If someone drops `_pgdm` under a running pool, the next ledger read sees the missing relation, forgets the stamp and checks again.

### `execute_step` {#execute_step}

<!-- dorm:sig pgdorm.migrate:execute_step -->
```python title="signature"
async def execute_step(
    conn: object,
    step: MigrationStep,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Execute one compiler-produced `MigrationStep` (typed DDL, binary query, or Python).

### `migration_events` {#migration_events}

<!-- dorm:sig pgdorm.migrate:migration_events -->
```python title="signature"
async def migration_events(
    pool: ReadPool,
    *,
    migration_record_id: int | None = None,
    schema: str | None = None,
) -> list[MigrationEventRecord]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return `_pgdm.migration_event_record` rows as hydrated `MigrationEventRecord`s.

### `migration_history` {#migration_history}

<!-- dorm:sig pgdorm.migrate:migration_history -->
```python title="signature"
async def migration_history(
    pool: ReadPool,
    *,
    schema: str | None = None,
) -> list[MigrationRecord]: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return all `_pgdm.migration_record` rows for `schema` as hydrated `MigrationRecord`s.

### `migration_steps` {#migration_steps}

<!-- dorm:sig pgdorm.migrate:migration_steps -->
```python title="signature"
async def migration_steps(
    pool: ReadPool,
    *,
    migration_record_id: int | None = None,
    schema: str | None = None,
) -> list[MigrationStepRecord]: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return `_pgdm.migration_step_record` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

<!-- dorm:sig pgdorm.migrate:plan_migration -->
```python title="signature"
async def plan_migration(
    pool: Pool,
    tables: MigrationTablesArg = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    policy: MigrationPolicy | None = None,
) -> MigrationPlan: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +3 more
<!-- /dorm:sig -->

Dry-run diff of `tables` against live `pg_catalog` and compile online steps.

### `new_migration_version` {#new_migration_version}

<!-- dorm:sig pgdorm.migrate:new_migration_version -->
```python title="signature"
def new_migration_version(*, now: datetime | None = None) -> str: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Generate a strictly monotonic UTC migration version (`YYYYMMDD_<6-char base-26 ms-of-day>`).

### `run_cli` {#run_cli}

<!-- dorm:sig pgdorm.migrate:run_cli -->
```python title="signature"
async def run_cli(argv: Sequence[str] | None = None) -> int: ...
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Public `run_cli` export from `pgdorm.migrate`.

### `LockPolicy` {#LockPolicy}

<!-- dorm:sig pgdorm.migrate:LockPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LockPolicy:
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    lease_seconds: int = 300
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md)
<!-- /dorm:sig -->

Lock timeout, retry, and lease settings for online migration execution (`sync_schema` and `upgrade_schema`). Multi-schema migrations acquire blocking PostgreSQL advisory locks in deterministic sorted schema order with retry on transient lock contention, preventing AB-BA deadlocks across concurrent workers.

### `MigrationTarget` {#MigrationTarget}

<!-- dorm:sig pgdorm.migrate:MigrationTarget -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationTarget:
    tables: RegistryItem | Iterable[RegistryItem] = ()
    schema: str | None = None
    schemas: tuple[str, ...] = ()
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md)
<!-- /dorm:sig -->

Structured schema-boundary and table/registry target (`tables`, `schema`, `schemas`, `ignore_tables`) accepted by `plan_migration`, `sync_schema`, `baseline_schema`, `upgrade_schema`, and `check_drift`. See [Online Migrations](../story/19_online_migrations.md).

### `sync_schema` {#sync_schema}

<!-- dorm:sig pgdorm.migrate:sync_schema -->
```python title="signature"
async def sync_schema(
    pool: Pool,
    tables: MigrationTablesArg,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "sync",
    policy: MigrationPolicy | None = None,
) -> MigrationRecord | None: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +4 more
<!-- /dorm:sig -->

Mode A: zero-file declarative sync returning the persisted `_pgdm.migration_record` record.

### `plan_upgrade` {#plan_upgrade}

<!-- dorm:sig pgdorm.migrate:plan_upgrade -->
```python title="signature"
async def plan_upgrade(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: MigrationTablesArg = (),
    to: str | None = None,
    policy: MigrationPolicy | None = None,
) -> UpgradeDryRunPlan: ...
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Computes a read-only dry-run plan (`UpgradeDryRunPlan`) of pending versioned migrations, transaction batches, lock levels, hazards, and compiled SQL without executing DDL or mutating `_pgdm`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `UpgradeDryRunPlan` {#UpgradeDryRunPlan}

<!-- dorm:sig pgdorm.migrate:UpgradeDryRunPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeDryRunPlan:
    schema: str
    migrations: tuple[PlannedMigrationUpgrade, ...] = ()
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Dry-run preview returned by `plan_upgrade(...)` and `pgdorm migration upgrade --dry-run`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `upgrade_schema` {#upgrade_schema}

<!-- dorm:sig pgdorm.migrate:upgrade_schema -->
```python title="signature"
async def upgrade_schema(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: MigrationTablesArg = None,
    to: str | None = None,
    target_version: str | None = None,
    policy: MigrationPolicy | None = None,
) -> list[MigrationRecord]: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +3 more
<!-- /dorm:sig -->

Mode B: apply ordered `pgdm.Migration` values with checksum & baseline verification. `MigrationApp.resolve_migrations(migrations_dir=...)` resolves revisions uniformly across programmatic `app.upgrade()` / `app.baseline()` and CLI `pgdorm migration upgrade` / `pgdorm baseline` (explicit `migrations_dir` override → `app.migrations` → auto-discovered `app.migrations_dir`). When a mixed transactional and non-transactional migration fails mid-way, re-running resumes safely from the first incomplete step, recording already-applied steps as `MigrationEventType.STEP_SKIP` in `_pgdm.migration_event_record` and attributing exact failing steps inside transactional DDL batches via caller-relative `stmt_index`. Raises `TypeError` if `migrations` contains any non-`Migration` entry (such as a persisted `MigrationRecord` row returned by `baseline_schema()` or `sync_schema()`).

## Migration Chains & Ledger

### `verify_migration_chain` {#verify_migration_chain}

<!-- dorm:sig pgdorm.migrate:verify_migration_chain -->
```python title="signature"
def verify_migration_chain(migrations: Sequence[Migration]) -> None: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Verify strictly monotonic UTC migration versions and adjacent `after_snapshot_hash == before_snapshot_hash` continuity.

### `discover_migrations` {#discover_migrations}

<!-- dorm:sig pgdorm.migrate:discover_migrations -->
```python title="signature"
def discover_migrations(
    directory: Path | str, *, verify_chain: bool = True
) -> tuple[Migration, ...]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Load sorted `Migration` values from a filesystem directory (`Path` / path string) or Python package, reading `.py` migration modules and verifying chain continuity (`verify_chain=True`).

### `MigrationMode` {#MigrationMode}

<!-- dorm:sig pgdorm.migrate:MigrationMode -->
```python title="signature"
MigrationMode = MigrationModeType
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationRecord` {#MigrationRecord}

<!-- dorm:sig pgdorm.migrate:MigrationRecord -->
```python title="signature"
class MigrationRecord(Table, schema=PGDORM_SCHEMA):
    migration_record_id: Col[int] = pk()
    target_schema: Col[str] = col()
    version: Col[str] = col()
    parent_version: Col[str | None] = col(default=None)
    title: Col[str] = col()
    migration_mode_type_id: Col[MigrationModeType] = fk(
        MigrationModeType, on_delete=OnDelete.RESTRICT
    )
    migration_status_type_id: Col[MigrationStatusType] = fk(
        MigrationStatusType, on_delete=OnDelete.RESTRICT
    )
    checksum: Col[UUID] = col()
    managed_schemas: Col[list[str] | None] = col(default=None)
    before_snapshot_hash: Col[str | None] = col(default=None)
    after_snapshot_hash: Col[str | None] = col(default=None)
    locked_by: Col[str | None] = col(default=None)
    lease_expires_at: Col[datetime | None] = col(default=None)
    backend_pid: Col[int | None] = col(default=None)
    started_at: Col[datetime] = created_at()
    finished_at: Col[datetime | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    error_detail: Col[str | None] = col(default=None)
    @property
    def slug(self) -> str: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Persisted migration execution record in `_pgdm.migration_record` (returned by `baseline_schema()`, `sync_schema()`, `upgrade_schema()`, and `migration_history()`). Distinct from code-defined `pgdm.Migration` definitions: passing a `MigrationRecord` into `MigrationApp(..., migrations=...)` or `upgrade_schema(..., migrations=...)` raises `TypeError`.

### `MigrationStatus` {#MigrationStatus}

<!-- dorm:sig pgdorm.migrate:MigrationStatus -->
```python title="signature"
MigrationStatus = MigrationStatusType
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationStepRecord` {#MigrationStepRecord}

<!-- dorm:sig pgdorm.migrate:MigrationStepRecord -->
```python title="signature"
class MigrationStepRecord(Table, schema=PGDORM_SCHEMA):
    migration_step_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    step_index: Col[int] = col()
    op_kind: Col[str] = col()
    target_table: Col[str | None] = col(default=None)
    sql_text: Col[str | None] = col(default=None)
    lock_mode_type_id: Col[LockModeType] = fk(LockModeType, on_delete=OnDelete.RESTRICT)
    hazard_level_type_id: Col[HazardLevelType] = fk(HazardLevelType, on_delete=OnDelete.RESTRICT)
    transactional: Col[bool] = col()
    migration_status_type_id: Col[MigrationStatusType] = fk(
        MigrationStatusType, on_delete=OnDelete.RESTRICT
    )
    duration_ms: Col[int] = col(default=0)
    executed_at: Col[datetime] = created_at()
    error_detail: Col[str | None] = col(default=None)
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Persisted per-step DDL or `RunPython` execution row in `_pgdm.migration_step_record` (returned by `migration_steps()`). Tracks `step_index`, `op_kind`, `target_table`, compiled `sql_text`, lock mode, hazard level, transactional flag, status (`MigrationStatus`), and `duration_ms`.

### `MigrationEventRecord` {#MigrationEventRecord}

<!-- dorm:sig pgdorm.migrate:MigrationEventRecord -->
```python title="signature"
class MigrationEventRecord(Table, schema=PGDORM_SCHEMA):
    migration_event_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    migration_event_type_id: Col[MigrationEventType] = fk(
        MigrationEventType, on_delete=OnDelete.RESTRICT
    )
    step_index: Col[int | None] = col(default=None)
    duration_ms: Col[int | None] = col(default=None)
    detail: Col[str | None] = col(default=None)
    created_at: Col[datetime] = created_at()
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Immutable append-only migration audit event stored in `_pgdm.migration_event_record` (returned by `migration_events()`), recording lifecycle transitions (`MigrationEventType`), `step_index`, `duration_ms`, and optional diagnostic `detail`.

### `MigrationEventType` {#MigrationEventType}

<!-- dorm:sig pgdorm.migrate:MigrationEventType -->
```python title="signature"
class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA): ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Lookup `TypeTable` in `_pgdm` classifying migration audit events: `START`, `STEP_OK`, `STEP_FAIL`, `COMPLETE`, `BASELINE`, `DRIFT`, and `STEP_SKIP` (emitted when resuming a partially failed mixed transactional / non-transactional migration past already-committed steps).

### `LegacyMigrationRecord` {#LegacyMigrationRecord}

<!-- dorm:sig pgdorm.migrate:LegacyMigrationRecord -->
```python title="signature"
class LegacyMigrationRecord(Table, schema=PGDORM_SCHEMA):
    legacy_migration_record_id: Col[int] = pk()
    migration_record_id: Col[int] = fk(MigrationRecord, on_delete=OnDelete.CASCADE)
    target_schema: Col[str] = col()
    source: Col[str] = col()
    legacy_id: Col[str] = col()
    parent_ids: Col[str | None] = col(default=None)
    title: Col[str] = col(default="")
    source_file: Col[str] = col(default="")
    applied_at: Col[datetime | None] = col(default=None)
    imported_at: Col[datetime] = created_at()
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Imported provenance row stored in `_pgdm.legacy_migration_record` by `adopt_schema()` / `pgdorm adopt`, preserving external `source_tool`, `legacy_id`, `app_label`, `title`, `parent_ids`, and `applied_at` metadata linked to the adopting `MigrationRecord`.

---

## Migration Exceptions

### `ChecksumMismatchError` {#ChecksumMismatchError}

<!-- dorm:sig pgdorm.migrate:ChecksumMismatchError -->
```python title="signature"
class ChecksumMismatchError(MigrationError): ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `DriftError` {#DriftError}

<!-- dorm:sig pgdorm.migrate:DriftError -->
```python title="signature"
class DriftError(MigrationError): ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `HistoryDivergenceError` {#HistoryDivergenceError}

<!-- dorm:sig pgdorm.migrate:HistoryDivergenceError -->
```python title="signature"
class HistoryDivergenceError(MigrationError): ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Raised when local migration history diverges from `_pgdm.migration_record` (missing applied revisions, broken snapshot hash chains, or dirty failed migrations).

### `MigrationError` {#MigrationError}

<!-- dorm:sig pgdorm.migrate:MigrationError -->
```python title="signature"
class MigrationError(RuntimeError): ...
```

Used in: [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `MigrationLockError` {#MigrationLockError}

<!-- dorm:sig pgdorm.migrate:MigrationLockError -->
```python title="signature"
class MigrationLockError(MigrationError): ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `UnsafeMigrationError` {#UnsafeMigrationError}

<!-- dorm:sig pgdorm.migrate:UnsafeMigrationError -->
```python title="signature"
class UnsafeMigrationError(MigrationError): ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

---

---

## Migration Enums (`pgdorm.migrate.enums`)

Strict `StrEnum` option namespaces exposed as `pgdm.enums.*` and re-exported as types from `pgdorm.typing`.

### `enums` {#enums}

<!-- dorm:sig pgdorm.migrate:enums -->
```python title="signature"
from pgdorm.migrate import enums as enums
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Submodule namespace holding all migration `StrEnum` option types (`pgdm.enums.*`).

### `ConstraintKind` {#ConstraintKind}

<!-- dorm:sig pgdorm.typing:ConstraintKind -->
```python title="signature"
class ConstraintKind(StrEnum):
    FK = "fk"
    PK = "pk"
    UNIQUE = "unique"
    CHECK = "check"
    TEMPORAL = "temporal"
    EXCLUDE = "exclude"
    UNKNOWN = "unknown"
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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

### `CollationProvider` {#CollationProvider}

<!-- dorm:sig pgdorm.typing:CollationProvider -->
```python title="signature"
class CollationProvider(StrEnum):
    ICU = "icu"
    LIBC = "libc"
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

PostgreSQL collation provider enum (`ICU`, `LIBC`, `BUILTIN`) accepted by `pgdm.CreateCollation(..., provider=pgdm.enums.CollationProvider.ICU)`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `GrantTargetKind` {#GrantTargetKind}

<!-- dorm:sig pgdorm.typing:GrantTargetKind -->
```python title="signature"
class GrantTargetKind(StrEnum):
    SCHEMA = "schema"
    TABLE = "table"
    SEQUENCES = "sequences"
    DEFAULT_TABLES = "default_tables"
    DEFAULT_SEQUENCES = "default_sequences"
```
<!-- /dorm:sig -->

Object scope discriminator (`SCHEMA`, `TABLE`, `SEQUENCES`, `DEFAULT_TABLES`, `DEFAULT_SEQUENCES`) carried by `GrantSnapshot` entries during RBAC introspection and diffing. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Errors & Linters](errors-and-linters.md) | [Migrations: Snapshots & Diff →](migrations-snapshots-and-diff.md) |
<!-- /dorm:nav -->
