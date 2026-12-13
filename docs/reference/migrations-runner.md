# Migrations: Runner, Ledger & Exceptions

Core execution lifecycle (`sync_schema`, `upgrade_schema`, `rollback_schema`, `baseline_schema`), tamper-sealed structural JSON manifests, automatic ledger-backed rollbacks, `_pgdorm` ledger records, structured migration exceptions, and `pgdorm.migrate.enums`. See [Renovations Ch. 3 — Versioned Migrations](../migrations/03_versioned_migrations.md), [Chapter 19](../story/19_online_migrations.md), and sibling references: [Snapshots & Diff](migrations-snapshots-and-diff.md), [Operations](migrations-ops.md), and [Assimilation](migrations-assimilation.md).

---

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

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `assert_migration_roundtrip` {#assert_migration_roundtrip}

<!-- dorm:sig pgdorm.migrate:assert_migration_roundtrip -->
```python title="signature"
async def assert_migration_roundtrip(
    pool: Pool,
    app: MigrationApp,
    *,
    allow_destructive: bool = True,
    allow_breaking: bool = True,
) -> None: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Assert that a `MigrationApp` upgrades cleanly with zero drift, rolls back completely, and re-upgrades cleanly.

### `backfill_batches` {#backfill_batches}

<!-- dorm:sig pgdorm.migrate:backfill_batches -->
```python title="signature"
async def backfill_batches[T: Table](
    pool: Pool,
    table: type[T],
    *,
    where: Expr[bool],
    set: Mapping[ColBase | str, BackfillValue],  # noqa: A002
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
    schemas: Sequence[str] | None = None
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False
    verify_checksums: bool = True
    allow_newer_migrations: bool = False
    ignore_tables: frozenset[str] = frozenset()
    manage_objects: bool | None = None
    views: Sequence[type[View]] = ()
    routines: Sequence[RoutineSpec] = ()
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +3 more
<!-- /dorm:sig -->

Shared execution policy (`schemas`, `online`, `lock_policy`, `ignore_tables`, `verify_checksums`, `allow_newer_migrations`, `manage_objects`, `views`, `routines`) for `plan_migration`, `sync_schema`, and `upgrade_schema`.

### `baseline_schema` {#baseline_schema}

<!-- dorm:sig pgdorm.migrate:baseline_schema -->
```python title="signature"
async def baseline_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "baseline",
    as_of: Migration | None = None,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationRecord: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`.

### `check_drift` {#check_drift}

<!-- dorm:sig pgdorm.migrate:check_drift -->
```python title="signature"
async def check_drift(
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    ignore_tables: frozenset[str] = frozenset(),
) -> DriftReport: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +3 more
<!-- /dorm:sig -->

Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state.

### `ensure_pgdorm_schema` {#ensure_pgdorm_schema}

<!-- dorm:sig pgdorm.migrate:ensure_pgdorm_schema -->
```python title="signature"
async def ensure_pgdorm_schema(pool: Pool) -> None: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +8 more
<!-- /dorm:sig -->

Self-hosted bootstrap & self-migration of the internal `_pgdorm` schema.

The bootstrap stamps a fingerprint of the ledger layout into `_pgdorm.ledger_layout`, and each pool remembers the stamp once it has seen it. After that, `ensure_pgdorm_schema` and the ledger reads (`migration_history`, …) cost no extra round trip. The first call on a new pool reads the stamp in 1 round trip. Only a missing or different stamp takes the locked introspect-and-diff path. If someone drops `_pgdorm` under a running pool, the next ledger read sees the missing relation, forgets the stamp and checks again.

### `execute_step` {#execute_step}

<!-- dorm:sig pgdorm.migrate:execute_step -->
```python title="signature"
async def execute_step(conn: Pool | Transaction, step: MigrationStep) -> None: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python).

### `migration_events` {#migration_events}

<!-- dorm:sig pgdorm.migrate:migration_events -->
```python title="signature"
async def migration_events(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationEventRecord]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return `_pgdorm.migration_event` rows as hydrated `MigrationEventRecord`s.

### `migration_history` {#migration_history}

<!-- dorm:sig pgdorm.migrate:migration_history -->
```python title="signature"
async def migration_history(pool: Pool, *, schema: str | None = None) -> list[MigrationRecord]: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s.

### `migration_steps` {#migration_steps}

<!-- dorm:sig pgdorm.migrate:migration_steps -->
```python title="signature"
async def migration_steps(
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationStepRecord]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Return `_pgdorm.migration_step` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

<!-- dorm:sig pgdorm.migrate:plan_migration -->
```python title="signature"
async def plan_migration(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> MigrationPlan: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +5 more
<!-- /dorm:sig -->

Dry-run diff of `tables` against live `pg_catalog` and compile online steps.

### `new_migration_version` {#new_migration_version}

<!-- dorm:sig pgdorm.migrate:new_migration_version -->
```python title="signature"
def new_migration_version(*, now: datetime | None = None) -> str: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Generate a strictly monotonic UTC migration version (`YYYYMMDD_<6-char base-26 ms-of-day>`).

### `run_cli` {#run_cli}

<!-- dorm:sig pgdorm.migrate:run_cli -->
```python title="signature"
async def run_cli(argv: Sequence[str]) -> int: ...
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

Lock timeout, retry, and lease settings for online migration execution (`sync_schema` and `upgrade_schema`).

### `sync_schema` {#sync_schema}

<!-- dorm:sig pgdorm.migrate:sync_schema -->
```python title="signature"
async def sync_schema(
    pool: Pool,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry,
    *,
    title: str,
    schema: str | None = None,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    allow_drift: bool = False,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> MigrationRecord | None: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +6 more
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
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    to: str | None = None,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> list[MigrationRecord]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · +3 more
<!-- /dorm:sig -->

Mode B: apply ordered `pgm.Migration` values with checksum & baseline verification.

### `reverse_migration` {#reverse_migration}

<!-- dorm:sig pgdorm.migrate:reverse_migration -->
```python title="signature"
def reverse_migration(
    migration: Migration,
    before: SchemaSnapshot,
    *,
    schema: str | None = None,
    online: bool = True,
) -> MigrationPlan: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Pure in-memory two-phase reversal of a `Migration` given its exact `before: SchemaSnapshot`. Replays forward ops to capture intermediate snapshots, then inverts every op LIFO into a compiled `MigrationPlan` (or raises `IrreversibleMigrationError` before any DB I/O).

### `plan_rollback` {#plan_rollback}

<!-- dorm:sig pgdorm.migrate:plan_rollback -->
```python title="signature"
async def plan_rollback(
    pool: Pool,
    *,
    steps: int | None = None,
    to: str | None = None,
    schema: str | None = None,
    migrations: Sequence[Migration] = (),
    online: bool = True,
    verify_checksums: bool = True,
) -> list[RollbackStepPlan]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Plan automatic ledger-backed reverse migrations (`steps=` or `to=`) from `_pgdorm.migration` snapshots without acquiring locks or mutating PostgreSQL.

### `rollback_schema` {#rollback_schema}

<!-- dorm:sig pgdorm.migrate:rollback_schema -->
```python title="signature"
async def rollback_schema(
    pool: Pool,
    *,
    steps: int | None = None,
    to: str | None = None,
    schema: str | None = None,
    migrations: Sequence[Migration] = (),
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    options: RollbackOptions = _DEFAULT_ROLLBACK_OPTIONS,
) -> list[MigrationRecord]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Roll back applied migrations newest-to-oldest (`steps=` or `to=`, mutually exclusive; defaults to `steps=1`) using persisted ledger snapshots, pre-flight hazard gates (`allow_destructive`, `allow_breaking`), atomic single-transaction execution (when all steps are transactional), and post-rollback live `pg_catalog` canonical-hash verification.

### `RollbackOptions` {#RollbackOptions}

<!-- dorm:sig pgdorm.migrate:RollbackOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RollbackOptions:
    schemas: Sequence[str] | None = None
    tables: Sequence[AnyTable] = ()
    online: bool = True
    lock_policy: LockPolicy = _DEFAULT_LOCK_POLICY
    verify_checksums: bool = True
    verify_snapshot: bool = True
    ignore_tables: frozenset[str] = frozenset()
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Execution, lock, checksum, and post-rollback snapshot verification options for `rollback_schema()`.

### `RollbackStepPlan` {#RollbackStepPlan}

<!-- dorm:sig pgdorm.migrate:RollbackStepPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RollbackStepPlan:
    record: MigrationRecord
    plan: MigrationPlan
    target_before_snapshot: SchemaSnapshot
    expected_after_hash: str | None
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Single planned rollback target returned by `plan_rollback()`, pairing the applied `MigrationRecord`, compiled reverse `MigrationPlan`, target `SchemaSnapshot`, and `expected_after_hash`.

---

## Structural JSON Manifests & Ledger

### `MIGRATION_JSON_SCHEMA_VERSION` {#MIGRATION_JSON_SCHEMA_VERSION}

<!-- dorm:sig pgdorm.migrate:MIGRATION_JSON_SCHEMA_VERSION -->
```python title="signature"
MIGRATION_JSON_SCHEMA_VERSION: Final[int] = 1
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md)
<!-- /dorm:sig -->

Schema version integer (`1`) stamped into tamper-sealed structural `<slug>.json` migration manifests (`Migration.to_dict()` / `render_migration_json()`).

### `render_migration_json` {#render_migration_json}

<!-- dorm:sig pgdorm.migrate:render_migration_json -->
```python title="signature"
def render_migration_json(plan: MigrationPlan, *, indent: int = 2) -> str: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Render a tamper-sealed structural `<slug>.json` manifest from a `MigrationPlan`, embedding `schema_version`, `checksum`, `before_snapshot_hash`, `after_snapshot_hash`, and typed `ops`.

### `verify_migration_chain` {#verify_migration_chain}

<!-- dorm:sig pgdorm.migrate:verify_migration_chain -->
```python title="signature"
def verify_migration_chain(
    migrations: Sequence[Migration], *, initial_snapshot: SchemaSnapshot | None = None
) -> None: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Verify strictly monotonic UTC migration versions, adjacent `after_snapshot_hash == before_snapshot_hash` continuity, and (when `initial_snapshot` is provided) full deterministic in-memory replay.

### `discover_migrations` {#discover_migrations}

<!-- dorm:sig pgdorm.migrate:discover_migrations -->
```python title="signature"
def discover_migrations(
    source: str | Path, *, verify_checksums: bool = True, verify_chain: bool = True
) -> tuple[Migration, ...]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Load sorted `Migration` values from a filesystem directory (`Path` / path string) or Python package, reading both tamper-sealed `.json` manifests (with checksum verification enabled by default) and `.py` modules, and verifying chain continuity (`verify_chain=True`).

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
MigrationRecord = Migration
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Persisted migration execution record in `_pgdorm.migration`.

### `MigrationStatus` {#MigrationStatus}

<!-- dorm:sig pgdorm.migrate:MigrationStatus -->
```python title="signature"
MigrationStatus = MigrationStatusType
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

---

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

Raised when local migration history diverges from `_pgdorm.migration` (missing applied revisions, broken snapshot hash chains, dirty failed migrations, or invalid rollback targets).

### `IrreversibleMigrationError` {#IrreversibleMigrationError}

<!-- dorm:sig pgdorm.migrate:IrreversibleMigrationError -->
```python title="signature"
class IrreversibleMigrationError(MigrationError): ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Raised when `reverse_migration()`, `plan_rollback()`, or `rollback_schema()` encounters an operation that cannot be safely inverted (such as `RunPython` without `reverse_fn`, `DropPolicy`, `DropSequence`, `BackfillEnumFk`, or a `BASELINE` ledger entry).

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

Strict `StrEnum` option namespaces exposed as `pgm.enums.*` and re-exported as types from `pgdorm.typing`.

### `enums` {#enums}

<!-- dorm:sig pgdorm.migrate:enums -->
```python title="signature"
import pgdorm.migrate.enums as enums  # noqa: PLR0402
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · [4 · Legacy Assimilation](../story/field_notes_legacy_assimilation.md)
<!-- /dorm:sig -->

Submodule namespace holding all migration `StrEnum` option types (`pgm.enums.*`), including `MigrationFormat` (`JSON` / `PYTHON`) for `pgdorm migration render --format`.

### `AdoptOutputFormat` {#AdoptOutputFormat}

<!-- dorm:sig pgdorm.typing:AdoptOutputFormat -->
```python title="signature"
class AdoptOutputFormat(StrEnum):
    TEXT = "text"
    JSON = "json"
    SQL = "sql"
```
<!-- /dorm:sig -->

CLI output format for `pgdorm adopt plan` (`TEXT`, `JSON`, `SQL`).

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

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Errors & Linters](errors-and-linters.md) | [Migrations: Snapshots & Diff →](migrations-snapshots-and-diff.md) |
<!-- /dorm:nav -->
