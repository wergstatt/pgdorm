# Migrations: Runner, Ledger & Exceptions

Core execution lifecycle (`sync_schema`, `upgrade_schema`, `baseline_schema`), `_pgdm` ledger records, structured migration exceptions, and `pgdorm.migrate.enums`. See [Renovations Ch. 3 — Versioned Migrations](../migrations/03_versioned_migrations.md), [Chapter 19](../story/19_online_migrations.md), [Adopting Existing Databases](../assimilation/index.md), and sibling references: [Snapshots & Diff](migrations-snapshots-and-diff.md) and [Operations](migrations-ops.md).

---

## Execution & Lifecycle

### `apply_ddl` {#apply_ddl}

<!-- dorm:sig pgdorm.migrate:apply_ddl -->
<!-- /dorm:sig -->

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `backfill_batches` {#backfill_batches}

<!-- dorm:sig pgdorm.migrate:backfill_batches -->
<!-- /dorm:sig -->

Keyset-paginated, lock-timeout-guarded batched backfill helper safe inside `RunPython(atomic=False)` (retries `55P03` without skipping rows and renews the active migration lease).

### `MigrationPolicy` {#MigrationPolicy}

<!-- dorm:sig pgdorm.migrate:MigrationPolicy -->
<!-- /dorm:sig -->

Shared execution policy (`schemas`, `online`, `lock_policy`, `ignore_tables`, `verify_checksums`, `allow_newer_migrations`) for `plan_migration`, `sync_schema`, and `upgrade_schema`.

### `baseline_schema` {#baseline_schema}

<!-- dorm:sig pgdorm.migrate:baseline_schema -->
<!-- /dorm:sig -->

Adopt an existing schema (e.g. from `create_all()`) into `_pgdm.migration_record`. Enforces closed-world foreign-key closure across the managed `schemas=` boundary so unmanaged cross-schema FK targets fail loudly before recording a baseline. Returns a persisted `MigrationRecord` ledger row — **not** a code-defined `pgdm.Migration`. Do not pass the return value of `baseline_schema()` (or `sync_schema()`) into `MigrationApp(..., migrations=...)` or `upgrade_schema(..., migrations=...)`, both of which reject `MigrationRecord` entries with `TypeError`.

### `AdoptOptions` {#AdoptOptions}

<!-- dorm:sig pgdorm.migrate:AdoptOptions -->
<!-- /dorm:sig -->

Configuration dataclass for `adopt_schema(...)` (ignore tables, title override, and adoption flags). See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `AdoptResult` {#AdoptResult}

<!-- dorm:sig pgdorm.migrate:AdoptResult -->
<!-- /dorm:sig -->

Result returned by `adopt_schema(...)`, containing the recorded baseline row, imported `LegacyMigrationRecord` provenance rows, and inferred ignore tables. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `adopted_history` {#adopted_history}

<!-- dorm:sig pgdorm.migrate:adopted_history -->
<!-- /dorm:sig -->

Returns imported `LegacyMigrationRecord` provenance rows from `_pgdm.legacy_migration_record` for `schema=`. Accepts any `ReadPool`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `adopt_schema` {#adopt_schema}

<!-- dorm:sig pgdorm.migrate:adopt_schema -->
<!-- /dorm:sig -->

Baseline an existing schema whose history lives in an external version table (`alembic_version` or `django_migrations`) and record imported provenance rows in `_pgdm.legacy_migration_record` alongside the new `_pgdm.migration_record` baseline row. Automatically adds the external version table to `ignore_tables` so subsequent `check_drift()` calls stay clean. Pass `versions_dir=` to parse full revision lineage graphs when adopting from an `alembic_version` directory. See [Adopting Existing Databases](../assimilation/index.md) and [Coming From Another ORM?](../guide/coming-from-other-orms.md).

### `check_drift` {#check_drift}

<!-- dorm:sig pgdorm.migrate:check_drift -->
<!-- /dorm:sig -->

Compare last `_pgdm.migration_record` snapshot against live `pg_catalog` state.

### `ensure_pgdorm_schema` {#ensure_pgdorm_schema}

<!-- dorm:sig pgdorm.migrate:ensure_pgdorm_schema -->
<!-- /dorm:sig -->

Self-hosted bootstrap & self-migration of the internal `_pgdm` schema.

The bootstrap stamps a fingerprint of the ledger layout into `_pgdm.ledger_layout`, and each pool remembers the stamp once it has seen it. After that, `ensure_pgdorm_schema` and the ledger reads (`migration_history`, …) cost no extra round trip. The first call on a new pool reads the stamp in 1 round trip. Only a missing or different stamp takes the locked introspect-and-diff path. If someone drops `_pgdm` under a running pool, the next ledger read sees the missing relation, forgets the stamp and checks again.

### `execute_step` {#execute_step}

<!-- dorm:sig pgdorm.migrate:execute_step -->
<!-- /dorm:sig -->

Execute one compiler-produced `MigrationStep` (typed DDL, binary query, or Python).

### `migration_events` {#migration_events}

<!-- dorm:sig pgdorm.migrate:migration_events -->
<!-- /dorm:sig -->

Return `_pgdm.migration_event_record` rows as hydrated `MigrationEventRecord`s.

### `migration_history` {#migration_history}

<!-- dorm:sig pgdorm.migrate:migration_history -->
<!-- /dorm:sig -->

Return all `_pgdm.migration_record` rows for `schema` as hydrated `MigrationRecord`s.

### `migration_steps` {#migration_steps}

<!-- dorm:sig pgdorm.migrate:migration_steps -->
<!-- /dorm:sig -->

Return `_pgdm.migration_step_record` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

<!-- dorm:sig pgdorm.migrate:plan_migration -->
<!-- /dorm:sig -->

Dry-run diff of `tables` against live `pg_catalog` and compile online steps.

### `new_migration_version` {#new_migration_version}

<!-- dorm:sig pgdorm.migrate:new_migration_version -->
<!-- /dorm:sig -->

Generate a strictly monotonic UTC migration version (`YYYYMMDD_<6-char base-26 ms-of-day>`).

### `run_cli` {#run_cli}

<!-- dorm:sig pgdorm.migrate:run_cli -->
<!-- /dorm:sig -->

Public `run_cli` export from `pgdorm.migrate`.

### `LockPolicy` {#LockPolicy}

<!-- dorm:sig pgdorm.migrate:LockPolicy -->
<!-- /dorm:sig -->

Lock timeout, retry, and lease settings for online migration execution (`sync_schema` and `upgrade_schema`). Multi-schema migrations acquire blocking PostgreSQL advisory locks in deterministic sorted schema order with retry on transient lock contention, preventing AB-BA deadlocks across concurrent workers.

### `MigrationTarget` {#MigrationTarget}

<!-- dorm:sig pgdorm.migrate:MigrationTarget -->
<!-- /dorm:sig -->

Structured schema-boundary and table/registry target (`tables`, `schema`, `schemas`, `ignore_tables`) accepted by `plan_migration`, `sync_schema`, `baseline_schema`, `upgrade_schema`, and `check_drift`. See [Online Migrations](../story/19_online_migrations.md).

### `sync_schema` {#sync_schema}

<!-- dorm:sig pgdorm.migrate:sync_schema -->
<!-- /dorm:sig -->

Mode A: zero-file declarative sync returning the persisted `_pgdm.migration_record` record.

### `plan_upgrade` {#plan_upgrade}

<!-- dorm:sig pgdorm.migrate:plan_upgrade -->
<!-- /dorm:sig -->

Computes a read-only dry-run plan (`UpgradeDryRunPlan`) of pending versioned migrations, transaction batches, lock levels, hazards, and compiled SQL without executing DDL or mutating `_pgdm`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `UpgradeDryRunPlan` {#UpgradeDryRunPlan}

<!-- dorm:sig pgdorm.migrate:UpgradeDryRunPlan -->
<!-- /dorm:sig -->

Dry-run preview returned by `plan_upgrade(...)` and `pgdorm migration upgrade --dry-run`. See [CLI & CI Gates](../migrations/07_cli_and_ci_gates.md).

### `upgrade_schema` {#upgrade_schema}

<!-- dorm:sig pgdorm.migrate:upgrade_schema -->
<!-- /dorm:sig -->

Mode B: apply ordered `pgdm.Migration` values with checksum & baseline verification. `MigrationApp.resolve_migrations(migrations_dir=...)` resolves revisions uniformly across programmatic `app.upgrade()` / `app.baseline()` and CLI `pgdorm migration upgrade` / `pgdorm baseline` (explicit `migrations_dir` override → `app.migrations` → auto-discovered `app.migrations_dir`). When a mixed transactional and non-transactional migration fails mid-way, re-running resumes safely from the first incomplete step, recording already-applied steps as `MigrationEventType.STEP_SKIP` in `_pgdm.migration_event_record` and attributing exact failing steps inside transactional DDL batches via caller-relative `stmt_index`. Raises `TypeError` if `migrations` contains any non-`Migration` entry (such as a persisted `MigrationRecord` row returned by `baseline_schema()` or `sync_schema()`).

## Migration Chains & Ledger

### `verify_migration_chain` {#verify_migration_chain}

<!-- dorm:sig pgdorm.migrate:verify_migration_chain -->
<!-- /dorm:sig -->

Verify strictly monotonic UTC migration versions and adjacent `after_snapshot_hash == before_snapshot_hash` continuity.

### `discover_migrations` {#discover_migrations}

<!-- dorm:sig pgdorm.migrate:discover_migrations -->
<!-- /dorm:sig -->

Load sorted `Migration` values from a filesystem directory (`Path` / path string) or Python package, reading `.py` migration modules and verifying chain continuity (`verify_chain=True`).

### `MigrationMode` {#MigrationMode}

<!-- dorm:sig pgdorm.migrate:MigrationMode -->
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationRecord` {#MigrationRecord}

<!-- dorm:sig pgdorm.migrate:MigrationRecord -->
<!-- /dorm:sig -->

Persisted migration execution record in `_pgdm.migration_record` (returned by `baseline_schema()`, `sync_schema()`, `upgrade_schema()`, and `migration_history()`). Distinct from code-defined `pgdm.Migration` definitions: passing a `MigrationRecord` into `MigrationApp(..., migrations=...)` or `upgrade_schema(..., migrations=...)` raises `TypeError`.

### `MigrationStatus` {#MigrationStatus}

<!-- dorm:sig pgdorm.migrate:MigrationStatus -->
<!-- /dorm:sig -->

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationStepRecord` {#MigrationStepRecord}

<!-- dorm:sig pgdorm.migrate:MigrationStepRecord -->
<!-- /dorm:sig -->

Persisted per-step DDL or `RunPython` execution row in `_pgdm.migration_step_record` (returned by `migration_steps()`). Tracks `step_index`, `op_kind`, `target_table`, compiled `sql_text`, lock mode, hazard level, transactional flag, status (`MigrationStatus`), and `duration_ms`.

### `MigrationEventRecord` {#MigrationEventRecord}

<!-- dorm:sig pgdorm.migrate:MigrationEventRecord -->
<!-- /dorm:sig -->

Immutable append-only migration audit event stored in `_pgdm.migration_event_record` (returned by `migration_events()`), recording lifecycle transitions (`MigrationEventType`), `step_index`, `duration_ms`, and optional diagnostic `detail`.

### `MigrationEventType` {#MigrationEventType}

<!-- dorm:sig pgdorm.migrate:MigrationEventType -->
<!-- /dorm:sig -->

Lookup `TypeTable` in `_pgdm` classifying migration audit events: `START`, `STEP_OK`, `STEP_FAIL`, `COMPLETE`, `BASELINE`, `DRIFT`, and `STEP_SKIP` (emitted when resuming a partially failed mixed transactional / non-transactional migration past already-committed steps).

### `LegacyMigrationRecord` {#LegacyMigrationRecord}

<!-- dorm:sig pgdorm.migrate:LegacyMigrationRecord -->
<!-- /dorm:sig -->

Imported provenance row stored in `_pgdm.legacy_migration_record` by `adopt_schema()` / `pgdorm adopt`, preserving external `source_tool`, `legacy_id`, `app_label`, `title`, `parent_ids`, and `applied_at` metadata linked to the adopting `MigrationRecord`.

---

## Migration Exceptions

### `ChecksumMismatchError` {#ChecksumMismatchError}

<!-- dorm:sig pgdorm.migrate:ChecksumMismatchError -->
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `DriftError` {#DriftError}

<!-- dorm:sig pgdorm.migrate:DriftError -->
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `HistoryDivergenceError` {#HistoryDivergenceError}

<!-- dorm:sig pgdorm.migrate:HistoryDivergenceError -->
<!-- /dorm:sig -->

Raised when local migration history diverges from `_pgdm.migration_record` (missing applied revisions, broken snapshot hash chains, or dirty failed migrations).

### `MigrationError` {#MigrationError}

<!-- dorm:sig pgdorm.migrate:MigrationError -->
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `MigrationLockError` {#MigrationLockError}

<!-- dorm:sig pgdorm.migrate:MigrationLockError -->
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

### `UnsafeMigrationError` {#UnsafeMigrationError}

<!-- dorm:sig pgdorm.migrate:UnsafeMigrationError -->
<!-- /dorm:sig -->

Base exception for all Python-side pgdorm errors.

---

---

## Migration Enums (`pgdorm.migrate.enums`)

Strict `StrEnum` option namespaces exposed as `pgdm.enums.*` and re-exported as types from `pgdorm.typing`.

### `enums` {#enums}

<!-- dorm:sig pgdorm.migrate:enums -->
<!-- /dorm:sig -->

Submodule namespace holding all migration `StrEnum` option types (`pgdm.enums.*`).

### `ConstraintKind` {#ConstraintKind}

<!-- dorm:sig pgdorm.typing:ConstraintKind -->
<!-- /dorm:sig -->

Constraint classification accepted by `DropConstraint` (`FK`, `PK`, `UNIQUE`, `CHECK`, `TEMPORAL`, `UNKNOWN`).

### `DependencyState` {#DependencyState}

<!-- dorm:sig pgdorm.typing:DependencyState -->
<!-- /dorm:sig -->

Dependency graph edge target state (`PRESENT`, `ABSENT`).

### `CollationProvider` {#CollationProvider}

<!-- dorm:sig pgdorm.typing:CollationProvider -->
<!-- /dorm:sig -->

PostgreSQL collation provider enum (`ICU`, `LIBC`, `BUILTIN`) accepted by `pgdm.CreateCollation(..., provider=pgdm.enums.CollationProvider.ICU)`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `GrantTargetKind` {#GrantTargetKind}

<!-- dorm:sig pgdorm.typing:GrantTargetKind -->
<!-- /dorm:sig -->

Object scope discriminator (`SCHEMA`, `TABLE`, `SEQUENCES`, `DEFAULT_TABLES`, `DEFAULT_SEQUENCES`) carried by `GrantSnapshot` entries during RBAC introspection and diffing. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Errors & Linters](errors-and-linters.md) | [Migrations: Snapshots & Diff →](migrations-snapshots-and-diff.md) |
<!-- /dorm:nav -->
