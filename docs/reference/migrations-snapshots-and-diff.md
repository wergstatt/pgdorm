# Migrations: Snapshots, Diff & Introspection

Schema snapshots, `pg_catalog` introspection models, structural diffing, drift detection, and lock/hazard analysis. See [Renovations Ch. 1 — Blueprints & Sync](../migrations/01_blueprints_and_sync.md) and [Chapter 19](../story/19_online_migrations.md).

---

## Planning, Drift & Snapshots

### `compile_plan` {#compile_plan}

<!-- dorm:sig pgdorm.migrate:compile_plan -->
```python title="signature"
def compile_plan(
    ops: Sequence[PlanOp],
    *,
    schema: str = "public",
    version: str | None = None,
    title: str = "migration",
    online: bool = True,
    current_snapshot: SchemaSnapshot | None = None,
    target_snapshot: SchemaSnapshot | None = None,
    schemas: tuple[str, ...] = (),
) -> MigrationPlan: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +2 more
<!-- /dorm:sig -->

Compile typed `MigrationOp`s into online lock-safe `MigrationStep`s + hazards.

### `detect_drift` {#detect_drift}

<!-- dorm:sig pgdorm.migrate:detect_drift -->
```python title="signature"
def detect_drift(
    recorded: SchemaSnapshot,
    live: SchemaSnapshot,
    *,
    canonical_recorded: SchemaSnapshot | None = None,
) -> DriftReport: ...
```
<!-- /dorm:sig -->

Public `detect_drift` export from `pgdorm.migrate`.

### `detect_potential_renames` {#detect_potential_renames}

<!-- dorm:sig pgdorm.migrate:detect_potential_renames -->
```python title="signature"
def detect_potential_renames(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
) -> tuple[tuple[str, str, str], ...]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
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
    extension_schemas: Mapping[str, str] | None = None,
) -> tuple[PlanOp, ...]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Low-level structural diff primitive computing ordered `MigrationOp`s transforming `current` into `desired`. Application workflows should prefer [`plan_migration`](migrations-runner.md#plan_migration), [`MigrationApp.plan_offline`](migrations-ops.md#MigrationApp), and `pgdorm migration render --offline` rather than constructing manual model snapshots.

### `order_ops_by_dependencies` {#order_ops_by_dependencies}

<!-- dorm:sig pgdorm.migrate:order_ops_by_dependencies -->
```python title="signature"
def order_ops_by_dependencies(
    ops: Sequence[PlanOp],
    schema: str = "public",
    *,
    current: SchemaSnapshot | None = None,
) -> list[PlanOp]: ...
```
<!-- /dorm:sig -->

Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`).

### `render_python_migration` {#render_python_migration}

<!-- dorm:sig pgdorm.migrate:render_python_migration -->
```python title="signature"
def render_python_migration(
    plan: MigrationPlan,
    *,
    var_name: str | None = None,
) -> str: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Render a self-contained, type-check-clean `pgdm.Migration` data value from `plan`.

### `replay_migrations_to_snapshot` {#replay_migrations_to_snapshot}

<!-- dorm:sig pgdorm.migrate:replay_migrations_to_snapshot -->
```python title="signature"
def replay_migrations_to_snapshot(
    migrations: Sequence[object],
    *,
    schema: str = "public",
    schemas: Sequence[str] | None = None,
    base_snapshot: SchemaSnapshot | None = None,
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Deterministically replay a committed sequence of `pgdm.Migration` values from empty into a `SchemaSnapshot` entirely offline (zero database connection). Powers `MigrationApp.plan_offline()`, `pgdorm migration render --offline`, and `SnapshotTables.from_migrations()`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

### `SnapshotTables` {#SnapshotTables}

<!-- dorm:sig pgdorm.migrate:SnapshotTables -->
```python title="signature"
class SnapshotTables(Mapping[str, type[Table]]):
    @property
    def snapshot(self) -> SchemaSnapshot: ...
    def table(self, table_name: str, *, schema: str | None = None) -> type[Table]: ...
    def col(self, table_name: str, col_name: str, *, schema: str | None = None) -> Col[object]: ...
    @classmethod
    def from_migrations(
        cls,
        migrations: Sequence[object],
        *,
        schema: str = "public",
        schemas: Sequence[str] | None = None,
        base_snapshot: SchemaSnapshot | None = None,
    ) -> SnapshotTables: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Frozen mapping of snapshot-bound `pgd.Table` handles and typed `Col` descriptors (`tables.table(...)`, `tables.col(...)`, `SnapshotTables.from_migrations(...)`) for zero-raw-SQL `RunPython` backfills that stay immune to future edits in live `models.py`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

### `historical_table` {#historical_table}

<!-- dorm:sig pgdorm.migrate:historical_table -->
```python title="signature"
def historical_table(
    source: SchemaSnapshot | TableSnapshot,
    table_name: str | None = None,
    *,
    schema: str | None = None,
) -> type[Table]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Build a frozen, queryable `pgd.Table` subclass directly from a `TableSnapshot` or `SchemaSnapshot` for `RunPython` data backfills without coupling historical migrations to live `models.py`. See [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md).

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
    enforced: bool = True
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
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
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    not_null_constraint: str | None = None
    not_null_validated: bool = True
    server_managed: bool = False
    collation: str | None = None
    comment: str | None = None
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +1 more
<!-- /dorm:sig -->

ColumnSnapshot(*, name: str, pg_type: str, nullable: bool = False, not_null_constraint: str | None = None, not_null_validated: bool = True, primary_key: bool = False, identity: bool = False, default_sql: str | None = None, generated_expr: str | None = None, generated_stored: bool = False)

### `ExcludeSnapshot` {#ExcludeSnapshot}

<!-- dorm:sig pgdorm.migrate:ExcludeSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludeSnapshot:
    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...] = ()
    where_sql: str | None = None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Immutable `pg_catalog` snapshot of a PostgreSQL `EXCLUDE` constraint (`name`, `using`, `elements`, optional `where_sql`), diffed by `diff_snapshots(...)` and applied by `AddExclude`.

### `DriftItem` {#DriftItem}

<!-- dorm:sig pgdorm.typing:DriftItem -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str | None = None
    detail: str = ""
    schema: str | None = None
```
<!-- /dorm:sig -->

DriftItem(*, kind: str, table: str, detail: str)

### `DriftReport` {#DriftReport}

<!-- dorm:sig pgdorm.typing:DriftReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...] = ()
    has_baseline: bool = True
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()
    recorded_hash: str | None = None
    live_hash: str | None = None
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
    ref_table: str
    ref_columns: tuple[str, ...]
    ref_schema: str | None = None
    on_delete: str | None = None
    validated: bool = True
    enforced: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    period: bool = False
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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

Migration hazard severity level (`SAFE`, `LOCK_SENSITIVE`, `BREAKING`, `DESTRUCTIVE`).

### `IndexSnapshot` {#IndexSnapshot}

<!-- dorm:sig pgdorm.migrate:IndexSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    using: IndexMethod | str = IndexMethod.BTREE
    where_sql: str | None = None
    valid: bool = True
    nulls_not_distinct: bool = False
    column_orders: tuple[IndexOrder, ...] = ()
    opclasses: tuple[str | None, ...] = ()
    exprs: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

IndexSnapshot(*, name: str, columns: tuple[str, ...], column_orders: tuple[str, ...] = (), unique: bool = False, where_sql: str | None = None, valid: bool = True)

### `LockMode` {#LockMode}

<!-- dorm:sig pgdorm.migrate:LockMode -->
```python title="signature"
class LockMode(IntEnum):
    NONE = 1
    ACCESS_SHARE = 2
    ROW_SHARE = 3
    ROW_EXCLUSIVE = 4
    SHARE_UPDATE_EXCLUSIVE = 5
    SHARE = 6
    SHARE_ROW_EXCLUSIVE = 7
    EXCLUSIVE = 8
    ACCESS_EXCLUSIVE = 9
```
<!-- /dorm:sig -->

PostgreSQL lock mode acquired by a migration DDL step.

### `MigrationHazard` {#MigrationHazard}

<!-- dorm:sig pgdorm.typing:MigrationHazard -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    message: str
    table: str | None = None
    column: str | None = None
```
<!-- /dorm:sig -->

MigrationHazard(*, level: pgdorm.migrate._catalog._models.HazardLevel, code: str, table: str | None = None, message: str, suggestion: str | None = None)

### `MigrationStep` {#MigrationStep}

<!-- dorm:sig pgdorm.typing:MigrationStep -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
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
```
<!-- /dorm:sig -->

MigrationStep(*, action: StepAction, description: str, op_kind: str, target_table: str | None = None, transactional: bool = True, separate_tx: bool = False, lock_mode: pgdorm.migrate._catalog._models.LockMode = <LockMode.NONE: 1>, hazard_level: pgdorm.migrate._catalog._models.HazardLevel = <HazardLevel.SAFE: 1>, retry_on_lock_timeout: bool = False)

### `PartitionSnapshot` {#PartitionSnapshot}

<!-- dorm:sig pgdorm.migrate:PartitionSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: PartitionStrategy
    columns: tuple[str, ...]
```
<!-- /dorm:sig -->

PartitionSnapshot(*, strategy: str, columns: tuple[str, ...])

### `PgClass` {#PgClass}

<!-- dorm:sig pgdorm.migrate:PgClass -->
```python title="signature"
class PgClass(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    relname: Col[str] = col()
    relnamespace: Col[int] = logical_fk(PgNamespace)
    relkind: Col[str] = col()
    relpersistence: Col[str] = col()
    relrowsecurity: Col[bool] = col()
    relforcerowsecurity: Col[bool] = col()
    relispartition: Col[bool] = col()
    reloptions: Col[list[str] | None] = col(default=None)
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_class`.

### `PgNamespace` {#PgNamespace}

<!-- dorm:sig pgdorm.migrate:PgNamespace -->
```python title="signature"
class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Read-only ORM model for `pg_catalog.pg_namespace`.

### `SchemaSnapshot` {#SchemaSnapshot}

<!-- dorm:sig pgdorm.migrate:SchemaSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot] = field(default_factory=frozendict)
    schemas: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    roles: tuple[RoleSnapshot, ...] = ()
    grants: tuple[GrantSnapshot, ...] = ()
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
    columns: tuple[ColumnSnapshot, ...] = ()
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    excludes: tuple[ExcludeSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    partition_by: PartitionSnapshot | None = None
    unlogged: bool = False
    type_seeds: tuple[tuple[str, str], ...] = ()
    comment: str | None = None
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[PolicySnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

TableSnapshot(*, name: str, schema: str | None = None, columns: tuple[pgdorm.migrate._catalog._models.ColumnSnapshot, ...], primary_key_columns: tuple[str, ...] = (), primary_key_name: str | None = None, foreign_keys: tuple[pgdorm.migrate._catalog._models.FkSnapshot, ...] = (), unique_constraints: tuple[pgdorm.migrate._catalog._models.UniqueSnapshot, ...] = (), checks: tuple[pgdorm.migrate._catalog._models.CheckSnapshot, ...] = (), temporal_constraints: tuple[pgdorm.migrate._catalog._models.TemporalSnapshot, ...] = (), indexes: tuple[pgdorm.migrate._catalog._models.IndexSnapshot, ...] = (), preserved_constraints: tuple[str, ...] = (), partition_by: pgdorm.migrate._catalog._models.PartitionSnapshot | None = None, type_seeds: tuple[tuple[str, str], ...] = ())

### `TemporalSnapshot` {#TemporalSnapshot}

<!-- dorm:sig pgdorm.migrate:TemporalSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool = False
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
    nulls_not_distinct: bool = False
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

UniqueSnapshot(*, name: str, columns: tuple[str, ...])

### `canonicalize_snapshot_with_pg` {#canonicalize_snapshot_with_pg}

<!-- dorm:sig pgdorm.migrate:canonicalize_snapshot_with_pg -->
```python title="signature"
async def canonicalize_snapshot_with_pg(
    pool: ReadPool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Canonicalize CHECK/DEFAULT/generated expressions via PostgreSQL inside a rolled-back temp tx.

### `introspect_schema` {#introspect_schema}

<!-- dorm:sig pgdorm.migrate:introspect_schema -->
```python title="signature"
async def introspect_schema(
    pool: ReadPool,
    schema: str | None = None,
    *,
    schemas: Sequence[str] | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type] = (),
    tracked_roles: frozenset[str] = frozenset(),
    roles: Sequence[Role | str] = (),
) -> SchemaSnapshot: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries.

### `snapshot_from_tables` {#snapshot_from_tables}

<!-- dorm:sig pgdorm.migrate:snapshot_from_tables -->
```python title="signature"
def snapshot_from_tables(
    *tables: RegistryItem | Iterable[RegistryItem],
    schema: str = "public",
    schemas: Sequence[str] | None = None,
    roles: Sequence[Role | RoleSnapshot | str] = (),
    grants: Sequence[Grant | GrantSnapshot] = (),
    extensions: Sequence[Extension | str] = (),
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · +1 more
<!-- /dorm:sig -->

Convert `pgd.Table` classes into a canonical `SchemaSnapshot` matching live introspection.

## Schema Boundary, Partition & Policy Snapshots

### `CrossBoundaryFk` {#CrossBoundaryFk}

<!-- dorm:sig pgdorm.typing:CrossBoundaryFk -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CrossBoundaryFk:
    direction: str
    source_schema: str
    source_table: str
    constraint_name: str
    target_schema: str
    target_table: str
```
<!-- /dorm:sig -->

Foreign key crossing the closed-world managed-schema boundary (`outward` or `inward`).

### `PartitionBounds` {#PartitionBounds}

<!-- dorm:sig pgdorm:PartitionBounds -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBounds:
    MINVALUE: ClassVar[_PartitionBoundSentinel] = _MINVALUE
    MAXVALUE: ClassVar[_PartitionBoundSentinel] = _MAXVALUE
    kind: str  # "range" | "list" | "hash" | "default"
    values_sql: str | None = None
```

Used in: [Ch. 15 — A Million Door Scans](../story/15_partitioning_door_events.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Typed partition bound specification (`PartitionBounds.range(...)`, `.list(...)`, `.hash(...)`, `.default()`) for `Pool.create_partition(...)` and `Pool.attach_partition(...)`.

### `PolicySnapshot` {#PolicySnapshot}

<!-- dorm:sig pgdorm.migrate:PolicySnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot:
    name: str
    permissive: bool = True
    cmd: PolicyCmd = PolicyCmd.ALL
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL row-level security policy (`name`, `permissive`, `cmd`, `roles`, `using_sql`, `with_check_sql`) captured during catalog introspection and diffed against model policies.

### `RoleSnapshot` {#RoleSnapshot}

<!-- dorm:sig pgdorm.migrate:RoleSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RoleSnapshot:
    name: str
    members: tuple[str, ...] = ()
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Immutable snapshot of a declarative PostgreSQL capability role (`name`) captured during catalog introspection and diffed against `pgd.Registry.roles`.

### `GrantSnapshot` {#GrantSnapshot}

<!-- dorm:sig pgdorm.migrate:GrantSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSnapshot:
    role: str
    target_kind: GrantTargetKind
    schema: str
    table: str | None = None
    privileges: tuple[Privilege, ...] = ()
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL privilege grant (`role`, `target_kind`, `schema`, `table`, `privileges`) captured during catalog introspection and diffed against declarative `pgd.Grant` specs.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Runner & Ledger](migrations-runner.md) | [Migrations: Operations →](migrations-ops.md) |
<!-- /dorm:nav -->
