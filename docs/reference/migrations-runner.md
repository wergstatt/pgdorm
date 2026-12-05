# Migrations: Runner, Ledger & Exceptions

Core execution lifecycle (`sync_schema`, `upgrade_schema`, `baseline_schema`), `_pgdorm` ledger records, structured migration exceptions, and `pgdorm.migrate.enums`. See [Renovations Ch. 3 — Versioned Migrations](../migrations/03_versioned_migrations.md), [Chapter 19](../story/19_online_migrations.md), and sibling references: [Snapshots & Diff](migrations-snapshots-and-diff.md), [Operations](migrations-ops.md), and [Assimilation](migrations-assimilation.md).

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
<!-- /dorm:sig -->

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `baseline_schema` {#baseline_schema}

<!-- dorm:sig pgdorm.migrate:baseline_schema -->
```python title="signature"
async def baseline_schema(
    pool: Pool,
    tables: Sequence[AnyTable] = (),
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "baseline",
    as_of: Migration | None = None,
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
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] = (),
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

The bootstrap stamps a fingerprint of the ledger layout into `_pgdorm.ledger_layout`, and each pool remembers the stamp once it has seen it. After that, `ensure_pgdorm_schema` and the ledger reads (`migration_history`, …) cost no extra round trip. The first call on a new pool reads the stamp in 1 round trip. Only a missing or different stamp takes the locked introspect-and-diff path. If someone drops `_pgdorm` under a running pool, the next ledger read sees the missing relation, forgets the stamp and checks again.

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
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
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
    pool: Pool, *, schema: str | None = None, migration_id: int | None = None
) -> list[MigrationStepRecord]: ...
```
<!-- /dorm:sig -->

Return `_pgdorm.migration_step` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

<!-- dorm:sig pgdorm.migrate:plan_migration -->
```python title="signature"
async def plan_migration(
    pool: Pool,
    tables: Sequence[AnyTable],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "plan",
    online: bool = True,
    ignore_tables: frozenset[str] = frozenset(),
) -> MigrationPlan: ...
```
<!-- /dorm:sig -->

Dry-run diff of `tables` against live `pg_catalog` and compile online steps.

### `format_migration_slug` {#format_migration_slug}

<!-- dorm:sig pgdorm.migrate:format_migration_slug -->
```python title="signature"
def format_migration_slug(version: str, title: str) -> str: ...
```
<!-- /dorm:sig -->

Combine a canonical UTC migration version and normalized title slug (`YYYYMMDD_<6-char a-z>_<slug>`, with slug truncated cleanly to `<= 40` chars).

### `new_migration_version` {#new_migration_version}

<!-- dorm:sig pgdorm.migrate:new_migration_version -->
```python title="signature"
def new_migration_version(*, now: datetime | None = None) -> str: ...
```
<!-- /dorm:sig -->

Generate a strictly monotonic UTC migration version (`YYYYMMDD_<6-char base-26 ms-of-day>`).

### `parse_migration_version` {#parse_migration_version}

<!-- dorm:sig pgdorm.migrate:parse_migration_version -->
```python title="signature"
def parse_migration_version(version: str) -> datetime: ...
```
<!-- /dorm:sig -->

Decode a canonical `YYYYMMDD_<6-char base-26 ms-of-day>` migration version back to its exact timezone-aware UTC `datetime`.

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
    tables: Sequence[AnyTable],
    *,
    title: str,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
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
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] = (),
    online: bool = True,
    lock_timeout: str = "2s",
    statement_timeout: str = "30s",
    lock_retries: int = 3,
    lock_retry_delay: float = 0.2,
    allow_destructive: bool = False,
    allow_breaking: bool = False,
    verify_checksums: bool = True,
    allow_newer_migrations: bool = False,
    lease_seconds: int = 300,
    ignore_tables: frozenset[str] = frozenset(),
) -> list[MigrationRecord]: ...
```
<!-- /dorm:sig -->

Mode B: apply ordered `pgm.Migration` values with checksum & baseline verification.

---

## Migration Ledger & Constants

### `discover_migrations` {#discover_migrations}

<!-- dorm:sig pgdorm.migrate:discover_migrations -->
```python title="signature"
def discover_migrations(package: str) -> tuple[Migration, ...]: ...
```
<!-- /dorm:sig -->

Import every non-private module in `package`, collect `Migration` values sorted by UTC version, and validate strictly increasing versions.

### `HazardLevelType` {#HazardLevelType}

<!-- dorm:sig pgdorm.migrate:HazardLevelType -->
```python title="signature"
class HazardLevelType(TypeTable, schema=PGDORM_SCHEMA): ...
```
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `LockModeType` {#LockModeType}

<!-- dorm:sig pgdorm.migrate:LockModeType -->
```python title="signature"
class LockModeType(TypeTable, schema=PGDORM_SCHEMA): ...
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
class MigrationEventType(TypeTable, schema=PGDORM_SCHEMA): ...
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

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Errors & Linters](errors-and-linters.md) | [Migrations: Snapshots & Diff →](migrations-snapshots-and-diff.md) |
<!-- /dorm:nav -->
