# Migrations: Snapshots, Diff & Introspection

Schema snapshots, `pg_catalog` introspection models, structural diffing, drift detection, and lock/hazard analysis. See [Renovations Ch. 1 — Blueprints & Sync](../migrations/01_blueprints_and_sync.md) and [Chapter 19](../story/19_online_migrations.md).

---

## Planning, Drift & Snapshots

### `LEGACY_MIGRATION_TABLES` {#LEGACY_MIGRATION_TABLES}

<!-- dorm:sig pgdorm.migrate:LEGACY_MIGRATION_TABLES -->
```python title="signature"
LEGACY_MIGRATION_TABLES: frozenset[str] = ...  # 8 entries
```
<!-- /dorm:sig -->

Known legacy migration-tracking table names (Alembic, Django, Flyway, Prisma, etc.).

### `ONBOARDING_RULES` {#ONBOARDING_RULES}

<!-- dorm:sig pgdorm.migrate:ONBOARDING_RULES -->
```python title="signature"
ONBOARDING_RULES: tuple[OnboardingRule, ...] = ...  # 31 entries
```
<!-- /dorm:sig -->

Catalog of schema-assimilation compatibility rules evaluated by `audit_schema()`.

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

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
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

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED,
) -> tuple[MigrationOp, ...]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
<!-- /dorm:sig -->

Compute ordered declarative `MigrationOp`s transforming `current` into `desired`.

### `order_ops_by_dependencies` {#order_ops_by_dependencies}

<!-- dorm:sig pgdorm.migrate:order_ops_by_dependencies -->
```python title="signature"
def order_ops_by_dependencies(
    ops: Sequence[MigrationOp], *, schema: str, current: SchemaSnapshot | None = None
) -> list[MigrationOp]: ...
```
<!-- /dorm:sig -->

Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`).

### `render_python_migration` {#render_python_migration}

<!-- dorm:sig pgdorm.migrate:render_python_migration -->
```python title="signature"
def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Render a self-contained, type-check-clean `pgm.Migration` data value from `plan`.

---

## Catalog Introspection Models

### `CheckSnapshot` {#CheckSnapshot}

<!-- dorm:sig pgdorm.migrate:CheckSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_ToDictMixin):
    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

CheckSnapshot(*, name: str, expr_sql: str, validated: bool = True)

### `ColumnSnapshot` {#ColumnSnapshot}

<!-- dorm:sig pgdorm.migrate:ColumnSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot(_ToDictMixin):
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
    comment: str | None = None
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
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
    has_baseline: bool = True
```
<!-- /dorm:sig -->

DriftReport(*, schema: str, items: tuple[pgdorm.migrate._catalog._models.DriftItem, ...], invalid_indexes: tuple[tuple[str, str], ...] = (), unvalidated_constraints: tuple[tuple[str, str], ...] = ())

### `FkSnapshot` {#FkSnapshot}

<!-- dorm:sig pgdorm.migrate:FkSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    validated: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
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
class IndexSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[str, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None
    valid: bool = True
    using: str = "btree"
    opclass: str | None = None
    exprs: tuple[str | None, ...] = ()
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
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

PostgreSQL lock mode acquired by a migration DDL step.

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
class PartitionSnapshot(_ToDictMixin):
    strategy: str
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
    relnamespace: Col[int] = fk(PgNamespace.oid, on_delete=OnDelete.RESTRICT)
    relkind: Col[str] = col()
    relpersistence: Col[str] = col()
    relispartition: Col[bool] = col()
    relam: Col[int] = fk(PgAm.oid, on_delete=OnDelete.RESTRICT)
    relrowsecurity: Col[bool] = col()
    relforcerowsecurity: Col[bool] = col()
    reltuples: Col[Float4] = col()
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
    tables: Mapping[str, TableSnapshot]
    schemas: tuple[str, ...] = ()
    view_dependencies: tuple[ViewDependencySnapshot, ...] = ()
    extensions: tuple[str, ...] = ()
    schema_comment: str | None = None
    functions: tuple[FunctionSnapshot, ...] = ()
    views: tuple[ViewSnapshot, ...] = ()
    triggers: tuple[TriggerSnapshot, ...] = ()
    sequences: tuple[SequenceSnapshot, ...] = ()
    enums: tuple[EnumSnapshot, ...] = ()
```
<!-- /dorm:sig -->

SchemaSnapshot(*, schema: str, tables: collections.abc.Mapping[str, pgdorm.migrate._catalog._models.TableSnapshot], view_dependencies: tuple[pgdorm.migrate._catalog._view_deps.ViewDependencySnapshot, ...] = ())

### `TableSnapshot` {#TableSnapshot}

<!-- dorm:sig pgdorm.migrate:TableSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot(_ToDictMixin):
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
    unlogged: bool = False
    comment: str | None = None
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[PolicySnapshot, ...] = ()
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

TableSnapshot(*, name: str, schema: str | None = None, columns: tuple[pgdorm.migrate._catalog._models.ColumnSnapshot, ...], primary_key_columns: tuple[str, ...] = (), primary_key_name: str | None = None, foreign_keys: tuple[pgdorm.migrate._catalog._models.FkSnapshot, ...] = (), unique_constraints: tuple[pgdorm.migrate._catalog._models.UniqueSnapshot, ...] = (), checks: tuple[pgdorm.migrate._catalog._models.CheckSnapshot, ...] = (), temporal_constraints: tuple[pgdorm.migrate._catalog._models.TemporalSnapshot, ...] = (), indexes: tuple[pgdorm.migrate._catalog._models.IndexSnapshot, ...] = (), unmanaged_indexes: tuple[pgdorm.migrate._catalog._models.UnmanagedIndexSnapshot, ...] = (), preserved_constraints: tuple[str, ...] = (), partition_by: pgdorm.migrate._catalog._models.PartitionSnapshot | None = None, type_seeds: tuple[tuple[str, str], ...] = ())

### `TemporalSnapshot` {#TemporalSnapshot}

<!-- dorm:sig pgdorm.migrate:TemporalSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_ToDictMixin):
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
class UniqueSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

UniqueSnapshot(*, name: str, columns: tuple[str, ...])

### `UnmanagedIndexSnapshot` {#UnmanagedIndexSnapshot}

<!-- dorm:sig pgdorm.migrate:UnmanagedIndexSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot(_ToDictMixin):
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
async def canonicalize_snapshot_with_pg(
    pool: Pool,
    desired: SchemaSnapshot,
    *,
    installed_extensions: frozenset[str] | None = None,
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md)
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
    type_tables: Sequence[AnyTable] = (),
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · +1 more
<!-- /dorm:sig -->

Introspect live `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries.

### `snapshot_from_tables` {#snapshot_from_tables}

<!-- dorm:sig pgdorm.migrate:snapshot_from_tables -->
```python title="signature"
def snapshot_from_tables(
    *tables: AnyTable | Registry | FrozenRegistry,
    schema: str,
    views: Sequence[type[View]] = (),
    routines: Sequence[RoutineSpec] = (),
    schema_comment: str | None = None,
) -> SchemaSnapshot: ...
```

Used in: [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +2 more
<!-- /dorm:sig -->

Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection.

## Programmable Object Snapshots, Boundary & SQL Mirror

### `CrossBoundaryFk` {#CrossBoundaryFk}

<!-- dorm:sig pgdorm.migrate:CrossBoundaryFk -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CrossBoundaryFk:
    constraint_name: str
    source_schema: str
    source_table: str
    target_schema: str
    target_table: str
    direction: Literal["outward", "inward"]
```
<!-- /dorm:sig -->

Foreign key crossing the closed-world managed-schema boundary (`outward` or `inward`).

### `FunctionSnapshot` {#FunctionSnapshot}

<!-- dorm:sig pgdorm.migrate:FunctionSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FunctionSnapshot(_SqlBodyMixin):
    schema: str
    name: str
    identity_args: str = ""
    definition: str = ""
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL function, including `identity_args` and `body_sha256`.

### `ViewSnapshot` {#ViewSnapshot}

<!-- dorm:sig pgdorm.migrate:ViewSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ViewSnapshot(_SqlBodyMixin):
    schema: str
    name: str
    definition: str = ""
    materialized: bool = False
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL view or materialized view.

### `TriggerSnapshot` {#TriggerSnapshot}

<!-- dorm:sig pgdorm.migrate:TriggerSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerSnapshot(_SqlBodyMixin):
    schema: str
    table: str
    name: str
    definition: str = ""
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL trigger definition.

### `SequenceSnapshot` {#SequenceSnapshot}

<!-- dorm:sig pgdorm.migrate:SequenceSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SequenceSnapshot(_ToDictMixin):
    schema: str
    name: str
    data_type: str = "bigint"
    start_value: int = 1
    increment_by: int = 1
    cycle: bool = False
```
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL sequence.

### `EnumSnapshot` {#EnumSnapshot}

<!-- dorm:sig pgdorm.migrate:EnumSnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class EnumSnapshot(_ToDictMixin):
    schema: str
    name: str
    labels: tuple[str, ...] = ()
```
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL enum type and its ordered labels.

### `PartitionBounds` {#PartitionBounds}

<!-- dorm:sig pgdorm.migrate:PartitionBounds -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBounds:
    MINVALUE: ClassVar[_BoundLimit] = _MINVALUE
    MAXVALUE: ClassVar[_BoundLimit] = _MAXVALUE
    strategy: PartitionBoundStrategy
    lower: tuple[PartitionScalar, ...] = ()
    upper: tuple[PartitionScalar, ...] = ()
    values: tuple[PartitionScalar, ...] = ()
    modulus: int | None = None
    remainder: int | None = None
```

Used in: [Ch. 15 — A Million Door Scans](../story/15_partitioning_door_events.md)
<!-- /dorm:sig -->

Typed partition bound specification (`PartitionBounds.range(...)`, `.list(...)`, `.hash(...)`, `.default()`) for `Pool.create_partition(...)` and `Pool.attach_partition(...)`.

### `PolicySnapshot` {#PolicySnapshot}

<!-- dorm:sig pgdorm.migrate:PolicySnapshot -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot(_ToDictMixin):
    name: str
    permissive: bool = True
    cmd: str = "ALL"
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Immutable snapshot of a PostgreSQL row-level security policy (`name`, `permissive`, `cmd`, `roles`, `using_sql`, `with_check_sql`) enabling reversible `DropPolicy` and RLS `DropTable` rollbacks.

### `ObjectMirrorSyncResult` {#ObjectMirrorSyncResult}

<!-- dorm:sig pgdorm.typing:ObjectMirrorSyncResult -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorSyncResult:
    written: tuple[Path, ...]
    removed: tuple[Path, ...]
    unchanged: tuple[Path, ...]
```
<!-- /dorm:sig -->

Result of syncing the canonical on-disk SQL object mirror.

### `ObjectMirrorDrift` {#ObjectMirrorDrift}

<!-- dorm:sig pgdorm.typing:ObjectMirrorDrift -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorDrift:
    path: Path
    kind: Literal["missing", "modified", "extra"]
```
<!-- /dorm:sig -->

A single drift entry (`missing`, `modified`, or `extra`) found in the on-disk SQL object mirror.

### `ObjectMirrorCheckResult` {#ObjectMirrorCheckResult}

<!-- dorm:sig pgdorm.typing:ObjectMirrorCheckResult -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectMirrorCheckResult:
    drifts: tuple[ObjectMirrorDrift, ...]
```
<!-- /dorm:sig -->

Result of checking the canonical on-disk SQL object mirror against a snapshot.

### `object_mirror_path` {#object_mirror_path}

<!-- dorm:sig pgdorm.migrate:object_mirror_path -->
```python title="signature"
def object_mirror_path(
    migrations_dir: Path | str,
    *,
    schema: str,
    kind: ObjectMirrorKind,
    name: str,
    identity: str = "",
) -> Path: ...
```
<!-- /dorm:sig -->

Compute `<migrations_dir>/objects/<schema>/{functions,triggers,views}/<name>__<sig8>.sql`.

### `sync_object_mirror` {#sync_object_mirror}

<!-- dorm:sig pgdorm.migrate:sync_object_mirror -->
```python title="signature"
def sync_object_mirror(
    snapshot: SchemaSnapshot,
    migrations_dir: Path | str,
    *,
    prune: bool = True,
) -> ObjectMirrorSyncResult: ...
```

Used in: [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Write canonical SQL object mirror files to disk and optionally prune stale files.

### `check_object_mirror` {#check_object_mirror}

<!-- dorm:sig pgdorm.migrate:check_object_mirror -->
```python title="signature"
def check_object_mirror(
    snapshot: SchemaSnapshot,
    migrations_dir: Path | str,
) -> ObjectMirrorCheckResult: ...
```

Used in: [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Verify that the on-disk SQL object mirror matches a `SchemaSnapshot`.

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Runner & Ledger](migrations-runner.md) | [Migrations: Operations →](migrations-ops.md) |
<!-- /dorm:nav -->
