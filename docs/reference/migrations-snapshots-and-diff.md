# Migrations: Snapshots, Diff & Introspection

Schema snapshots, `pg_catalog` introspection models, structural diffing, drift detection, and lock/hazard analysis. See [Renovations Ch. 1 — Blueprints & Sync](../migrations/01_blueprints_and_sync.md) and [Chapter 19](../story/19_online_migrations.md).

---

## Planning, Drift & Snapshots

### `compile_plan` {#compile_plan}

<!-- dorm:sig pgdorm.migrate:compile_plan -->
<!-- /dorm:sig -->

Compile typed `MigrationOp`s into online lock-safe `MigrationStep`s + hazards.

### `detect_drift` {#detect_drift}

<!-- dorm:sig pgdorm.migrate:detect_drift -->
<!-- /dorm:sig -->

Public `detect_drift` export from `pgdorm.migrate`.

### `detect_potential_renames` {#detect_potential_renames}

<!-- dorm:sig pgdorm.migrate:detect_potential_renames -->
<!-- /dorm:sig -->

Return `(table, old_col, new_col)` hints where a dropped & added column share PG type.

### `diff_snapshots` {#diff_snapshots}

<!-- dorm:sig pgdorm.migrate:diff_snapshots -->
<!-- /dorm:sig -->

Low-level structural diff primitive computing ordered `MigrationOp`s transforming `current` into `desired`. Application workflows should prefer [`plan_migration`](migrations-runner.md#plan_migration), [`MigrationApp.plan_offline`](migrations-ops.md#MigrationApp), and `pgdorm migration render --offline` rather than constructing manual model snapshots.

### `order_ops_by_dependencies` {#order_ops_by_dependencies}

<!-- dorm:sig pgdorm.migrate:order_ops_by_dependencies -->
<!-- /dorm:sig -->

Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`).

### `render_python_migration` {#render_python_migration}

<!-- dorm:sig pgdorm.migrate:render_python_migration -->
<!-- /dorm:sig -->

Render a self-contained, type-check-clean `pgdm.Migration` data value from `plan`.

### `replay_migrations_to_snapshot` {#replay_migrations_to_snapshot}

<!-- dorm:sig pgdorm.migrate:replay_migrations_to_snapshot -->
<!-- /dorm:sig -->

Deterministically replay a committed sequence of `pgdm.Migration` values from empty into a `SchemaSnapshot` entirely offline (zero database connection). Powers `MigrationApp.plan_offline()`, `pgdorm migration render --offline`, and `SnapshotTables.from_migrations()`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

### `SnapshotTables` {#SnapshotTables}

<!-- dorm:sig pgdorm.migrate:SnapshotTables -->
<!-- /dorm:sig -->

Frozen mapping of snapshot-bound `pgd.Table` handles and typed `Col` descriptors (`tables.table(...)`, `tables.col(...)`, `SnapshotTables.from_migrations(...)`) for zero-raw-SQL `RunPython` backfills that stay immune to future edits in live `models.py`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

### `historical_table` {#historical_table}

<!-- dorm:sig pgdorm.migrate:historical_table -->
<!-- /dorm:sig -->

Build a frozen, queryable `pgd.Table` subclass directly from a `TableSnapshot` or `SchemaSnapshot` for `RunPython` data backfills without coupling historical migrations to live `models.py`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

---

## Catalog Introspection Models

### `CheckSnapshot` {#CheckSnapshot}

<!-- dorm:sig pgdorm.migrate:CheckSnapshot -->
<!-- /dorm:sig -->

CheckSnapshot(*, name: str, expr_sql: str, validated: bool = True)

### `ColumnSnapshot` {#ColumnSnapshot}

<!-- dorm:sig pgdorm.migrate:ColumnSnapshot -->
<!-- /dorm:sig -->

ColumnSnapshot(*, name: str, pg_type: str, nullable: bool = False, not_null_constraint: str | None = None, not_null_validated: bool = True, primary_key: bool = False, identity: bool = False, default_sql: str | None = None, generated_expr: str | None = None, generated_stored: bool = False)

### `ExcludeSnapshot` {#ExcludeSnapshot}

<!-- dorm:sig pgdorm.migrate:ExcludeSnapshot -->
<!-- /dorm:sig -->

Immutable `pg_catalog` snapshot of a PostgreSQL `EXCLUDE` constraint (`name`, `using`, `elements`, optional `where_sql`), diffed by `diff_snapshots(...)` and applied by `AddExclude`.

### `DriftItem` {#DriftItem}

<!-- dorm:sig pgdorm.typing:DriftItem -->
<!-- /dorm:sig -->

DriftItem(*, kind: str, table: str, detail: str)

### `DriftReport` {#DriftReport}

<!-- dorm:sig pgdorm.typing:DriftReport -->
<!-- /dorm:sig -->

DriftReport(*, schema: str, items: tuple[pgdorm.migrate._catalog._models.DriftItem, ...], invalid_indexes: tuple[tuple[str, str], ...] = (), unvalidated_constraints: tuple[tuple[str, str], ...] = ())

### `FkSnapshot` {#FkSnapshot}

<!-- dorm:sig pgdorm.migrate:FkSnapshot -->
<!-- /dorm:sig -->

FkSnapshot(*, name: str, columns: tuple[str, ...], ref_schema: str | None = None, ref_table: str, ref_columns: tuple[str, ...], on_delete: str | None = None, validated: bool = True, deferrable: bool = False, initially_deferred: bool = False)

### `HazardLevel` {#HazardLevel}

<!-- dorm:sig pgdorm.migrate:HazardLevel -->
<!-- /dorm:sig -->

Migration hazard severity level (`SAFE`, `LOCK_SENSITIVE`, `BREAKING`, `DESTRUCTIVE`).

### `IndexSnapshot` {#IndexSnapshot}

<!-- dorm:sig pgdorm.migrate:IndexSnapshot -->
<!-- /dorm:sig -->

IndexSnapshot(*, name: str, columns: tuple[str, ...], column_orders: tuple[str, ...] = (), unique: bool = False, where_sql: str | None = None, valid: bool = True)

### `LockMode` {#LockMode}

<!-- dorm:sig pgdorm.migrate:LockMode -->
<!-- /dorm:sig -->

PostgreSQL lock mode acquired by a migration DDL step.

### `MigrationHazard` {#MigrationHazard}

<!-- dorm:sig pgdorm.typing:MigrationHazard -->
<!-- /dorm:sig -->

MigrationHazard(*, level: pgdorm.migrate._catalog._models.HazardLevel, code: str, table: str | None = None, message: str, suggestion: str | None = None)

### `MigrationStep` {#MigrationStep}

<!-- dorm:sig pgdorm.typing:MigrationStep -->
<!-- /dorm:sig -->

MigrationStep(*, action: StepAction, description: str, op_kind: str, target_table: str | None = None, transactional: bool = True, separate_tx: bool = False, lock_mode: pgdorm.migrate._catalog._models.LockMode = <LockMode.NONE: 1>, hazard_level: pgdorm.migrate._catalog._models.HazardLevel = <HazardLevel.SAFE: 1>, retry_on_lock_timeout: bool = False)

### `PartitionSnapshot` {#PartitionSnapshot}

<!-- dorm:sig pgdorm.migrate:PartitionSnapshot -->
<!-- /dorm:sig -->

PartitionSnapshot(*, strategy: str, columns: tuple[str, ...])

### `PgClass` {#PgClass}

<!-- dorm:sig pgdorm.migrate:PgClass -->
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_class`.

### `PgNamespace` {#PgNamespace}

<!-- dorm:sig pgdorm.migrate:PgNamespace -->
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_namespace`.

### `SchemaSnapshot` {#SchemaSnapshot}

<!-- dorm:sig pgdorm.migrate:SchemaSnapshot -->
<!-- /dorm:sig -->

SchemaSnapshot(*, schema: str, tables: collections.abc.Mapping[str, pgdorm.migrate._catalog._models.TableSnapshot], view_dependencies: tuple[pgdorm.migrate._catalog._view_deps.ViewDependencySnapshot, ...] = ())

### `TableSnapshot` {#TableSnapshot}

<!-- dorm:sig pgdorm.migrate:TableSnapshot -->
<!-- /dorm:sig -->

TableSnapshot(*, name: str, schema: str | None = None, columns: tuple[pgdorm.migrate._catalog._models.ColumnSnapshot, ...], primary_key_columns: tuple[str, ...] = (), primary_key_name: str | None = None, foreign_keys: tuple[pgdorm.migrate._catalog._models.FkSnapshot, ...] = (), unique_constraints: tuple[pgdorm.migrate._catalog._models.UniqueSnapshot, ...] = (), checks: tuple[pgdorm.migrate._catalog._models.CheckSnapshot, ...] = (), temporal_constraints: tuple[pgdorm.migrate._catalog._models.TemporalSnapshot, ...] = (), indexes: tuple[pgdorm.migrate._catalog._models.IndexSnapshot, ...] = (), preserved_constraints: tuple[str, ...] = (), partition_by: pgdorm.migrate._catalog._models.PartitionSnapshot | None = None, type_seeds: tuple[tuple[str, str], ...] = ())

### `TemporalSnapshot` {#TemporalSnapshot}

<!-- dorm:sig pgdorm.migrate:TemporalSnapshot -->
<!-- /dorm:sig -->

TemporalSnapshot(*, name: str, columns: tuple[str, ...], range_column: str, is_primary_key: bool)

### `UniqueSnapshot` {#UniqueSnapshot}

<!-- dorm:sig pgdorm.migrate:UniqueSnapshot -->
<!-- /dorm:sig -->

UniqueSnapshot(*, name: str, columns: tuple[str, ...])

### `canonicalize_snapshot_with_pg` {#canonicalize_snapshot_with_pg}

<!-- dorm:sig pgdorm.migrate:canonicalize_snapshot_with_pg -->
<!-- /dorm:sig -->

Canonicalize CHECK/DEFAULT/generated expressions via PostgreSQL inside a rolled-back temp tx.

### `introspect_schema` {#introspect_schema}

<!-- dorm:sig pgdorm.migrate:introspect_schema -->
<!-- /dorm:sig -->

Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries.

### `snapshot_from_tables` {#snapshot_from_tables}

<!-- dorm:sig pgdorm.migrate:snapshot_from_tables -->
<!-- /dorm:sig -->

Convert `pgd.Table` classes into a canonical `SchemaSnapshot` matching live introspection.

## Schema Boundary, Partition & Policy Snapshots

### `CrossBoundaryFk` {#CrossBoundaryFk}

<!-- dorm:sig pgdorm.typing:CrossBoundaryFk -->
<!-- /dorm:sig -->

Foreign key crossing the closed-world managed-schema boundary (`outward` or `inward`).

### `PartitionBounds` {#PartitionBounds}

<!-- dorm:sig pgdorm:PartitionBounds -->
<!-- /dorm:sig -->

Typed partition bound specification (`PartitionBounds.range(...)`, `.list(...)`, `.hash(...)`, `.default()`) for `Pool.create_partition(...)` and `Pool.attach_partition(...)`.

### `PolicySnapshot` {#PolicySnapshot}

<!-- dorm:sig pgdorm.migrate:PolicySnapshot -->
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL row-level security policy (`name`, `permissive`, `cmd`, `roles`, `using_sql`, `with_check_sql`) captured during catalog introspection and diffed against model policies.

### `RoleSnapshot` {#RoleSnapshot}

<!-- dorm:sig pgdorm.migrate:RoleSnapshot -->
<!-- /dorm:sig -->

Immutable snapshot of a declarative PostgreSQL capability role (`name`) captured during catalog introspection and diffed against `pgd.Registry.roles`.

### `GrantSnapshot` {#GrantSnapshot}

<!-- dorm:sig pgdorm.migrate:GrantSnapshot -->
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL privilege grant (`role`, `target_kind`, `schema`, `table`, `privileges`) captured during catalog introspection and diffed against declarative `pgd.Grant` specs.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Runner & Ledger](migrations-runner.md) | [Migrations: Operations →](migrations-ops.md) |
<!-- /dorm:nav -->
