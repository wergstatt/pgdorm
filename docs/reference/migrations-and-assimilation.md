# Migrations & Assimilation Reference

Complete API reference for all 172 public exports of `pgdorm.migrate` — online PostgreSQL 18+ schema migrations, catalog introspection, AST diffing, lock-timeout guards, and legacy schema assimilation.

For conceptual walkthroughs and operational playbooks, see [Online Migrations](../story/19_online_migrations.md), [Schema Assimilation](../assimilation/index.md), and [Library Authors](../guide/library-authors.md).

## Execution & Lifecycle

### `apply_ddl` {#apply_ddl}

```python title="signature"
async def apply_ddl(conn: Pool | Transaction, *ops: MigrationOp, schema: str | None = None, online: bool = True) -> MigrationPlan: ...
```

Compile and execute typed `MigrationOp`s directly without writing to the ledger.

### `baseline_schema` {#baseline_schema}

```python title="signature"
async def baseline_schema(pool: Pool, tables: Sequence[type[Table]] = (), *, schema: str | None = None, version: str = '0000_baseline', name: str = 'baseline', ignore_tables: frozenset[str] = frozenset()) -> Migration: ...
```

Adopt an existing schema (e.g. from `create_all()`) into `_pgdorm.migration`.

### `check_drift` {#check_drift}

```python title="signature"
async def check_drift(pool: Pool, *, schema: str | None = None, tables: Sequence[type[Table]] = (), ignore_tables: frozenset[str] = frozenset()) -> DriftReport: ...
```

Compare last `_pgdorm.migration` snapshot against live `pg_catalog` state.

### `cli_main` {#cli_main}

```python title="signature"
def cli_main(argv: Sequence[str] | None = None) -> int: ...
```

Public `cli_main` export from `pgdorm.migrate`.

### `ensure_pgdorm_schema` {#ensure_pgdorm_schema}

```python title="signature"
async def ensure_pgdorm_schema(pool: Pool) -> None: ...
```

Self-hosted bootstrap & self-migration of the internal `_pgdorm` schema.

### `execute_step` {#execute_step}

```python title="signature"
async def execute_step(conn: Pool | Transaction, step: MigrationStep) -> None: ...
```

Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python).

### `migration_events` {#migration_events}

```python title="signature"
async def migration_events(pool: Pool, *, schema: str | None = None, migration_id: int | None = None) -> list[MigrationEvent]: ...
```

Return `_pgdorm.migration_event` rows as hydrated `MigrationEventRecord`s.

### `migration_history` {#migration_history}

```python title="signature"
async def migration_history(pool: Pool, *, schema: str | None = None) -> list[Migration]: ...
```

Return all `_pgdorm.migration` rows for `schema` as hydrated `MigrationRecord`s.

### `migration_steps` {#migration_steps}

```python title="signature"
async def migration_steps(pool: Pool, *, schema: str | None = None, migration_id: int | None = None) -> list[MigrationStep]: ...
```

Return `_pgdorm.migration_step` rows as hydrated `MigrationStepRecord`s.

### `plan_migration` {#plan_migration}

```python title="signature"
async def plan_migration(pool: Pool, tables: Sequence[type[Table]], *, schema: str | None = None, name: str = 'sync', version: str | None = None, online: bool = True, ignore_tables: frozenset[str] = frozenset()) -> MigrationPlan: ...
```

Dry-run diff of `tables` against live `pg_catalog` and compile PG 18 online steps.

### `run_cli` {#run_cli}

```python title="signature"
async def run_cli(argv: Sequence[str]) -> int: ...
```

Public `run_cli` export from `pgdorm.migrate`.

### `sync_schema` {#sync_schema}

```python title="signature"
async def sync_schema(pool: Pool, tables: Sequence[type[Table]], *, schema: str | None = None, name: str = 'sync', version: str | None = None, online: bool = True, lock_timeout: str = '2s', statement_timeout: str = '30s', lock_retries: int = 3, lock_retry_delay: float = 0.2, allow_destructive: bool = False, allow_breaking: bool = False, allow_drift: bool = False, lease_seconds: int = 300, ignore_tables: frozenset[str] = frozenset()) -> Migration | None: ...
```

Mode A: zero-file declarative sync returning the persisted `_pgdorm.migration` record.

### `upgrade_schema` {#upgrade_schema}

```python title="signature"
async def upgrade_schema(pool: Pool, migrations: Sequence[Migration], *, schema: str | None = None, tables: Sequence[type[Table]] = (), online: bool = True, lock_timeout: str = '2s', statement_timeout: str = '30s', lock_retries: int = 3, lock_retry_delay: float = 0.2, allow_destructive: bool = False, allow_breaking: bool = False, verify_checksums: bool = True, lease_seconds: int = 300, ignore_tables: frozenset[str] = frozenset()) -> list[Migration]: ...
```

Mode B: apply ordered `pg.Migration` values with checksum & baseline verification.

## Planning, Drift & Snapshots

### `LEGACY_MIGRATION_TABLES` {#LEGACY_MIGRATION_TABLES}

```python title="signature"
LEGACY_MIGRATION_TABLES: frozenset = frozenset({'spatial_ref_sys', '_prisma_migrations', 'flyway_schema_history', 'alembic_version', 'knex_migrations_lock', 'django_migrations', 'schema_migrations', 'ar_internal_metadata', 'knex_migrations'})
```

Build an immutable unordered collection of unique elements.

### `ONBOARDING_RULES` {#ONBOARDING_RULES}

```python title="signature"
ONBOARDING_RULES: object
```

Built-in immutable sequence.

### `OperationDependency` {#OperationDependency}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OperationDependency:
    kind: str
    schema: str
    table: str
    name: str
    state: DependencyState
```

Typed resource state produced or required by a `MigrationOp`.

### `PGDORM_LEDGER_TABLES` {#PGDORM_LEDGER_TABLES}

```python title="signature"
PGDORM_LEDGER_TABLES: object
```

Built-in immutable sequence.

### `PGDORM_SCHEMA` {#PGDORM_SCHEMA}

```python title="signature"
PGDORM_SCHEMA: str = '_pgdorm'
```

str(object='') -> str

### `RULE_BY_CODE` {#RULE_BY_CODE}

```python title="signature"
RULE_BY_CODE: object
```

frozendict() -> new empty immutable dictionary

### `apply_op` {#apply_op}

```python title="signature"
def apply_op(snapshot: SchemaSnapshot, op: MigrationOp) -> SchemaSnapshot: ...
```

Pure in-memory schema replay applying one `MigrationOp` with strict preconditions (`JQ2`).

### `apply_ops` {#apply_ops}

```python title="signature"
def apply_ops(snapshot: SchemaSnapshot, ops: Sequence[MigrationOp]) -> SchemaSnapshot: ...
```

Apply an ordered sequence of `MigrationOp`s to `snapshot` in memory.

### `compile_plan` {#compile_plan}

```python title="signature"
def compile_plan(ops: Sequence[MigrationOp], *, schema: str, version: str = 'plan', name: str = 'adhoc', online: bool = True, target_snapshot: SchemaSnapshot | None = None, current_snapshot: SchemaSnapshot | None = None) -> MigrationPlan: ...
```

Compile typed `MigrationOp`s into PG 18 online lock-safe `MigrationStep`s + hazards.

### `detect_drift` {#detect_drift}

```python title="signature"
def detect_drift(recorded: SchemaSnapshot, live: SchemaSnapshot) -> DriftReport: ...
```

Public `detect_drift` export from `pgdorm.migrate`.

### `detect_potential_renames` {#detect_potential_renames}

```python title="signature"
def detect_potential_renames(current: SchemaSnapshot, desired: SchemaSnapshot) -> tuple[tuple[str, str, str], ...]: ...
```

Return `(table, old_col, new_col)` hints where a dropped & added column share PG type.

### `diff_snapshots` {#diff_snapshots}

```python title="signature"
def diff_snapshots(current: SchemaSnapshot, desired: SchemaSnapshot, *, canonical_desired: SchemaSnapshot | None = None) -> tuple[MigrationOp, ...]: ...
```

Compute ordered declarative `MigrationOp`s transforming `current` into `desired`.

### `order_ops_by_dependencies` {#order_ops_by_dependencies}

```python title="signature"
def order_ops_by_dependencies(ops: Sequence[MigrationOp], *, schema: str, current: SchemaSnapshot | None = None) -> list[MigrationOp]: ...
```

Deterministically order migration ops via `graphlib.TopologicalSorter` (`DJ1`).

### `render_python_migration` {#render_python_migration}

```python title="signature"
def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str: ...
```

Render a self-contained, `ty`-clean `pgm.Migration` data value from `plan`.

## Migration Operations (`MigrationOp`)

### `AddCheck` {#AddCheck}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddCheck:
    table: str
    check: CheckSnapshot
```

AddCheck(*, table: str, check: pgdorm.migrate._catalog._models.CheckSnapshot)

### `AddColumn` {#AddColumn}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumn:
    table: str
    column: ColumnSnapshot
```

AddColumn(*, table: str, column: pgdorm.migrate._catalog._models.ColumnSnapshot)

### `AddColumnIdentity` {#AddColumnIdentity}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity:
    table: str
    column: str
```

AddColumnIdentity(*, table: str, column: str)

### `AddForeignKey` {#AddForeignKey}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddForeignKey:
    table: str
    fk: FkSnapshot
```

AddForeignKey(*, table: str, fk: pgdorm.migrate._catalog._models.FkSnapshot)

### `AddPrimaryKey` {#AddPrimaryKey}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddPrimaryKey:
    table: str
    name: str
    columns: tuple[str, ...]
```

AddPrimaryKey(*, table: str, name: str, columns: tuple[str, ...])

### `AddTemporalConstraint` {#AddTemporalConstraint}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddTemporalConstraint:
    table: str
    temporal: TemporalSnapshot
```

AddTemporalConstraint(*, table: str, temporal: pgdorm.migrate._catalog._models.TemporalSnapshot)

### `AddUnique` {#AddUnique}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddUnique:
    table: str
    unique: UniqueSnapshot
    transactional_only: bool = False
```

AddUnique(*, table: str, unique: pgdorm.migrate._catalog._models.UniqueSnapshot, transactional_only: bool = False)

### `AlterColumnExpression` {#AlterColumnExpression}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnExpression:
    table: str
    column: str
    old_expr: str | None = None
    new_expr: str
    stored: bool = False
```

AlterColumnExpression(*, table: str, column: str, old_expr: str | None = None, new_expr: str, stored: bool = False)

### `AlterColumnType` {#AlterColumnType}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AlterColumnType:
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None
```

AlterColumnType(*, table: str, column: str, old_type: str | None = None, new_type: str, using_sql: str | None = None)

### `AnalyzeTable` {#AnalyzeTable}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable:
    table: str
```

AnalyzeTable(*, table: str)

### `CreateIndex` {#CreateIndex}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateIndex:
    table: str
    index: IndexSnapshot
    partitioned: bool = False
```

CreateIndex(*, table: str, index: pgdorm.migrate._catalog._models.IndexSnapshot, partitioned: bool = False)

### `CreatePolicy` {#CreatePolicy}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicy:
    table: str
    name: str
    using_sql: str
    with_check_sql: str | None = None
```

CreatePolicy(*, table: str, name: str, using_sql: str, with_check_sql: str | None = None)

### `CreateSchema` {#CreateSchema}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema:
    schema: str
    if_not_exists: bool = True
```

CreateSchema(*, schema: str, if_not_exists: bool = True)

### `CreateTable` {#CreateTable}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTable:
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()
```

CreateTable(*, table: pgdorm.migrate._catalog._models.TableSnapshot, defer_fks: tuple[str, ...] = ())

### `DropColumn` {#DropColumn}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn:
    table: str
    column: str
```

DropColumn(*, table: str, column: str)

### `DropColumnDefault` {#DropColumnDefault}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault:
    table: str
    column: str
```

DropColumnDefault(*, table: str, column: str)

### `DropColumnIdentity` {#DropColumnIdentity}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnIdentity:
    table: str
    column: str
```

DropColumnIdentity(*, table: str, column: str)

### `DropConstraint` {#DropConstraint}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropConstraint:
    table: str
    name: str
    constraint_kind: Literal['fk', 'pk', 'unique', 'check', 'temporal', 'unknown'] = 'unknown'
```

DropConstraint(*, table: str, name: str, constraint_kind: Literal['fk', 'pk', 'unique', 'check', 'temporal', 'unknown'] = 'unknown')

### `DropIndex` {#DropIndex}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropIndex:
    table: str
    name: str
    partitioned: bool = False
```

DropIndex(*, table: str, name: str, partitioned: bool = False)

### `DropNotNull` {#DropNotNull}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropNotNull:
    table: str
    column: str
```

DropNotNull(*, table: str, column: str)

### `DropSchema` {#DropSchema}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema:
    schema: str
    if_exists: bool = True
    cascade: bool = False
```

DropSchema(*, schema: str, if_exists: bool = True, cascade: bool = False)

### `DropTable` {#DropTable}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropTable:
    table: str
    cascade: bool = False
```

DropTable(*, table: str, cascade: bool = False)

### `EnableRls` {#EnableRls}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class EnableRls:
    table: str
    force: bool = True
```

EnableRls(*, table: str, force: bool = True)

### `GrantSchema` {#GrantSchema}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSchema:
    schema: str
    role: str
    scope: GrantScopeName = 'schema_usage'
```

GrantSchema(*, schema: str, role: str, scope: GrantScopeName = 'schema_usage')

### `GrantScopeName` {#GrantScopeName}

```python title="signature"
type GrantScopeName = Literal['schema_usage', 'all_tables', 'all_sequences']
```

Type alias.

### `Migration` {#Migration}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    version: str
    name: str
    ops: tuple[MigrationOp, ...]
```

Pure immutable migration value (no subclassing ceremony required).

### `MigrationApp` {#MigrationApp}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    tables: tuple[type[Table], ...]
    migrations: tuple[Migration, ...] = ()
    schema: str = 'public'
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = '2s'
    statement_timeout: str = '30s'
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
```

Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`.

### `MigrationOp` {#MigrationOp}

```python title="signature"
type MigrationOp = CreateSchema | DropSchema | CreateTable | DropTable | RenameTable | AddColumn | DropColumn | RenameColumn | AlterColumnType | AlterColumnExpression | AddColumnIdentity | DropColumnIdentity | AddTemporalConstraint | SetColumnDefault | DropColumnDefault | SetNotNull | DropNotNull | AddForeignKey | AddCheck | AddUnique | AddPrimaryKey | RestartIdentity | DropConstraint | ValidateConstraint | CreateIndex | DropIndex | SyncTypeTable | AnalyzeTable | EnableRls | CreatePolicy | GrantSchema | RunPython
```

Type alias.

### `MigrationPlan` {#MigrationPlan}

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

MigrationPlan(*, version: str, name: str, ops: tuple[pgdorm.migrate._plan._ops.MigrationOp, ...], steps: tuple[pgdorm.migrate._catalog._models.MigrationStep, ...], hazards: tuple[pgdorm.migrate._catalog._models.MigrationHazard, ...], checksum: str, target_snapshot: pgdorm.migrate._catalog._models.SchemaSnapshot | None = None)

### `RenameColumn` {#RenameColumn}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameColumn:
    table: str
    old_name: str
    new_name: str
```

RenameColumn(*, table: str, old_name: str, new_name: str)

### `RenameTable` {#RenameTable}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameTable:
    old_name: str
    new_name: str
```

RenameTable(*, old_name: str, new_name: str)

### `RestartIdentity` {#RestartIdentity}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity:
    table: str
    column: str
    start_with: int
```

RestartIdentity(*, table: str, column: str, start_with: int)

### `RunPython` {#RunPython}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython:
    name: str
    fn: Callable[[Transaction], Awaitable[None]]
    target_table: str | None = None
```

RunPython(*, name: str, fn: collections.abc.Callable[[pgdorm.runtime._executors.Transaction], collections.abc.Awaitable[None]], target_table: str | None = None)

### `SetColumnDefault` {#SetColumnDefault}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault:
    table: str
    column: str
    default_sql: str
```

SetColumnDefault(*, table: str, column: str, default_sql: str)

### `SetNotNull` {#SetNotNull}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetNotNull:
    table: str
    column: str
    constraint_name: str | None = None
```

SetNotNull(*, table: str, column: str, constraint_name: str | None = None)

### `SyncTypeTable` {#SyncTypeTable}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable:
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
```

SyncTypeTable(*, table: str, pk_column: str, pk_pg_type: str, seeds: tuple[tuple[str, str], ...])

### `ValidateConstraint` {#ValidateConstraint}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ValidateConstraint:
    table: str
    name: str
```

ValidateConstraint(*, table: str, name: str)

### `add_check` {#add_check}

```python title="signature"
def add_check(table: type[Table] | str, *, name: str, expr_sql: str) -> AddCheck: ...
```

Public `add_check` export from `pgdorm.migrate`.

### `add_column` {#add_column}

```python title="signature"
def add_column(col: ColBase) -> AddColumn: ...
```

Build an `AddColumn` op directly from a typed `Table.col` descriptor.

### `add_primary_key` {#add_primary_key}

```python title="signature"
def add_primary_key(table: type[Table] | str, *columns: ColBase | str, name: str | None = None) -> AddPrimaryKey: ...
```

Public `add_primary_key` export from `pgdorm.migrate`.

### `add_unique` {#add_unique}

```python title="signature"
def add_unique(table: type[Table] | str, *columns: ColBase | str, name: str | None = None) -> AddUnique: ...
```

Public `add_unique` export from `pgdorm.migrate`.

### `analyze_table` {#analyze_table}

```python title="signature"
def analyze_table(table: type[Table] | str) -> AnalyzeTable: ...
```

Public `analyze_table` export from `pgdorm.migrate`.

### `create_index` {#create_index}

```python title="signature"
def create_index(table: type[Table] | str, *columns: ColBase | str, name: str | None = None, unique: bool = False, where_sql: str | None = None) -> CreateIndex: ...
```

Public `create_index` export from `pgdorm.migrate`.

### `create_policy` {#create_policy}

```python title="signature"
def create_policy(table: type[Table] | str, *, name: str, using_sql: str, with_check_sql: str | None = None) -> CreatePolicy: ...
```

Public `create_policy` export from `pgdorm.migrate`.

### `create_schema` {#create_schema}

```python title="signature"
def create_schema(schema: str, *, if_not_exists: bool = True) -> CreateSchema: ...
```

Public `create_schema` export from `pgdorm.migrate`.

### `drop_column` {#drop_column}

```python title="signature"
def drop_column(table: type[Table] | str, column: ColBase | str) -> DropColumn: ...
```

Public `drop_column` export from `pgdorm.migrate`.

### `drop_not_null` {#drop_not_null}

```python title="signature"
def drop_not_null(col: ColBase) -> DropNotNull: ...
```

Public `drop_not_null` export from `pgdorm.migrate`.

### `drop_schema` {#drop_schema}

```python title="signature"
def drop_schema(schema: str, *, if_exists: bool = True, cascade: bool = False) -> DropSchema: ...
```

Public `drop_schema` export from `pgdorm.migrate`.

### `enable_rls` {#enable_rls}

```python title="signature"
def enable_rls(table: type[Table] | str, *, force: bool = True) -> EnableRls: ...
```

Public `enable_rls` export from `pgdorm.migrate`.

### `grant_schema` {#grant_schema}

```python title="signature"
def grant_schema(schema: str, *, role: str, scope: GrantScopeName = 'schema_usage') -> GrantSchema: ...
```

Public `grant_schema` export from `pgdorm.migrate`.

### `rename_column` {#rename_column}

```python title="signature"
def rename_column(table: type[Table] | str, *, old: ColBase | str, new: ColBase | str) -> RenameColumn: ...
```

Public `rename_column` export from `pgdorm.migrate`.

### `rename_table` {#rename_table}

```python title="signature"
def rename_table(*, old: type[Table] | str, new: type[Table] | str) -> RenameTable: ...
```

Public `rename_table` export from `pgdorm.migrate`.

### `restart_identity` {#restart_identity}

```python title="signature"
def restart_identity(table: type[Table] | str, column: ColBase | str, *, start_with: int) -> RestartIdentity: ...
```

Public `restart_identity` export from `pgdorm.migrate`.

### `set_not_null` {#set_not_null}

```python title="signature"
def set_not_null(col: ColBase, *, constraint_name: str | None = None) -> SetNotNull: ...
```

Public `set_not_null` export from `pgdorm.migrate`.

### `sync_type_table` {#sync_type_table}

```python title="signature"
def sync_type_table(table: type[Table]) -> SyncTypeTable: ...
```

Public `sync_type_table` export from `pgdorm.migrate`.

## Schema Onboarding & Assimilation

### `AdoptionImpactWarning` {#AdoptionImpactWarning}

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

Warning when a planned rename/PK change impacts an unmanaged or dependent DB object.

### `AdoptionMap` {#AdoptionMap}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionMap:
    tables: Mapping[str, TableMapping] = frozendict()
    ignore_tables: frozenset[str] = frozenset()
    drop_tables: frozenset[str] = frozenset()
    enum_types: Mapping[str, tuple[str, ...]] = frozendict()
```

Bijective source->target mapping guaranteeing exact table/column targeting.

### `AdoptionPlan` {#AdoptionPlan}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionPlan:
    plan: MigrationPlan
    adoption: AdoptionMap
    impact_warnings: tuple[AdoptionImpactWarning, ...] = ()
    ignored_tables: frozenset[str] = frozenset()
    preserved_unmanaged_count: int = 0
```

Complete verified assimilation plan with compiled PG 18 steps and impact warnings.

### `AuditSeverity` {#AuditSeverity}

```python title="signature"
class AuditSeverity(IntEnum):
    INFO = 1
    UNMANAGED = 2
    MIGRATION_REQUIRED = 3
    BLOCKER = 4
```

Enum where members are also (and must be) ints

### `CatalogExtras` {#CatalogExtras}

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

Read-only inventory of PG objects outside `SchemaSnapshot` tables.

### `ExclusionConstraintInfo` {#ExclusionConstraintInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExclusionConstraintInfo:
    table: str
    name: str
    definition: str
```

ExclusionConstraintInfo(*, table: str, name: str, definition: str)

### `ExternalPlanPhases` {#ExternalPlanPhases}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalPlanPhases:
    transactional_steps: tuple[MigrationStep, ...]
    post_commit_steps: tuple[MigrationStep, ...]
```

Split a `MigrationPlan` into atomic transactional steps and post-commit online steps.

### `ExternalSqlExecutor` {#ExternalSqlExecutor}

```python title="signature"
type ExternalSqlExecutor = Callable[[str], Awaitable[object]]
```

Type alias.

### `FkMetaInfo` {#FkMetaInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FkMetaInfo:
    table: str
    name: str
    on_update: str | None = None
    deferrable: bool = False
```

FkMetaInfo(*, table: str, name: str, on_update: str | None = None, deferrable: bool = False)

### `OnboardingFinding` {#OnboardingFinding}

```python title="signature"
OnboardingFinding: object
```

OnboardingFinding(*, code: str, severity: pgdorm.migrate._assimilate._rules.AuditSeverity, category: RuleCategory, object_kind: str, object_name: str, table: str | None, message: str, suggestion: str, auto_fixable: bool, doc_anchor: str)

### `OnboardingReport` {#OnboardingReport}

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

Structured readiness checklist and agentic gap report for an existing PG schema.

### `OnboardingRule` {#OnboardingRule}

```python title="signature"
OnboardingRule: object
```

Single-source-of-truth compatibility rule shared by `audit_schema()` and docsgen.

### `OnboardingWorkflowStep` {#OnboardingWorkflowStep}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingWorkflowStep:
    phase: Literal['pre_ddl', 'ddl', 'post_ddl', 'post_commit']
    order: int
    summary: str
    detail: str
```

OnboardingWorkflowStep(*, phase: Literal['pre_ddl', 'ddl', 'post_ddl', 'post_commit'], order: int, summary: str, detail: str)

### `PkStrategy` {#PkStrategy}

```python title="signature"
type PkStrategy = Literal['rename', 'add_surrogate', 'keep']
```

Type alias.

### `RoutineInfo` {#RoutineInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RoutineInfo:
    name: str
    kind: Literal['function', 'procedure', 'aggregate', 'window']
    source: str = ''
    definition: str | None = None
```

RoutineInfo(*, name: str, kind: Literal['function', 'procedure', 'aggregate', 'window'], source: str = '', definition: str | None = None)

### `RuleCategory` {#RuleCategory}

```python title="signature"
type RuleCategory = Literal['naming', 'primary_key', 'type_table', 'types', 'constraints', 'indexes', 'unmanaged', 'unsupported']
```

Type alias.

### `ScaffoldMode` {#ScaffoldMode}

```python title="signature"
type ScaffoldMode = Literal['assimilate', 'bind']
```

Type alias.

### `ScaffoldResult` {#ScaffoldResult}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldResult:
    code: str
    adoption_map: AdoptionMap
    table_names: tuple[str, ...]
    warnings: tuple[str, ...] = ()
```

Generated compliant Python 3.15+ `pgdorm` models and paired `AdoptionMap`.

### `SupportStatus` {#SupportStatus}

```python title="signature"
type SupportStatus = Literal['supported', 'migratable', 'unmanaged', 'unsupported']
```

Type alias.

### `SurrogatePkType` {#SurrogatePkType}

```python title="signature"
type SurrogatePkType = Literal['bigint', 'uuidv7']
```

Type alias.

### `TableMapping` {#TableMapping}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TableMapping:
    target: str
    columns: Mapping[str, str] = frozendict()
    as_type_table: bool = False
    pk_strategy: PkStrategy = 'rename'
    migrate_serial_to_identity: bool = False
    migrate_uuid_to_uuidv7: bool = False
    surrogate_pk: SurrogatePkType = 'bigint'
```

Explicit assimilation rule mapping one existing table to its `pgdorm` target shape.

### `TriggerInfo` {#TriggerInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerInfo:
    name: str
    table: str
    function_name: str
    definition: str | None = None
```

TriggerInfo(*, name: str, table: str, function_name: str, definition: str | None = None)

### `TypeTableCandidate` {#TypeTableCandidate}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TypeTableCandidate:
    table: str
    pk_column: str
    pk_pg_type: str
    code_column: str
    code_pg_type: str
    referencing_tables: tuple[str, ...]
    confidence: Literal['high', 'medium']
    reason: str
```

TypeTableCandidate(*, table: str, pk_column: str, pk_pg_type: str, code_column: str, code_pg_type: str, referencing_tables: tuple[str, ...], confidence: Literal['high', 'medium'], reason: str)

### `ViewInfo` {#ViewInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ViewInfo:
    name: str
    materialized: bool = False
    depends_on_tables: tuple[str, ...] = ()
    definition: str | None = None
```

ViewInfo(*, name: str, materialized: bool = False, depends_on_tables: tuple[str, ...] = (), definition: str | None = None)

### `analyze_onboarding` {#analyze_onboarding}

```python title="signature"
def analyze_onboarding(snapshot: SchemaSnapshot, extras: CatalogExtras | None = None, *, ignore_tables: frozenset[str] = frozenset()) -> OnboardingReport: ...
```

Pure analyzer producing a deterministic readiness checklist & agentic gap report.

### `assimilate_column_name` {#assimilate_column_name}

```python title="signature"
def assimilate_column_name(raw: str) -> str: ...
```

Compute a compliant `snake_case` Python identifier for a column.

### `assimilate_table_name` {#assimilate_table_name}

```python title="signature"
def assimilate_table_name(raw: str, *, as_type_table: bool = False) -> str: ...
```

Compute a compliant singular `snake_case` target table name for full assimilation.

### `audit_schema` {#audit_schema}

```python title="signature"
async def audit_schema(conn: Pool | Transaction, *, schema: str | None = None, ignore_tables: frozenset[str] = frozenset(), include_definitions: bool = True) -> OnboardingReport: ...
```

Inspect a live PostgreSQL 18+ schema and return a full assimilation readiness report.

### `build_adoption_ops` {#build_adoption_ops}

```python title="signature"
def build_adoption_ops(live: SchemaSnapshot, desired: SchemaSnapshot, adoption: AdoptionMap, *, canonical_desired: SchemaSnapshot | None = None, allow_unmapped_drops: bool = False) -> tuple[MigrationOp, ...]: ...
```

Validate `adoption`, emit cycle-safe renames + PK assimilation, and diff remaining gaps.

### `detect_rename_impacts` {#detect_rename_impacts}

```python title="signature"
def detect_rename_impacts(adoption: AdoptionMap, live: SchemaSnapshot, extras: CatalogExtras) -> tuple[AdoptionImpactWarning, ...]: ...
```

Identify views, triggers, routines, CHECKs, and FKs affected by planned renames.

### `execute_plan_tx` {#execute_plan_tx}

```python title="signature"
async def execute_plan_tx(plan: MigrationPlan, execute_sql: ExternalSqlExecutor) -> int: ...
```

Feed compiled transactional DDL steps into a caller's external TX (e.g. `psycopg3`).

### `finalize_external` {#finalize_external}

```python title="signature"
async def finalize_external(pool: Pool, plan: MigrationPlan, *, tables: Sequence[type[Table]], schema: str | None = None, ignore_tables: frozenset[str] = frozenset(), lease_seconds: int = 300) -> Migration: ...
```

Run post-commit online steps (`CONCURRENTLY`/`VALIDATE`) and record ledger state.

### `introspect_catalog_extras` {#introspect_catalog_extras}

```python title="signature"
async def introspect_catalog_extras(conn: Pool | Transaction, schema: str, *, include_definitions: bool = True) -> CatalogExtras: ...
```

Read-only pipelined inspection of views, routines, triggers, enums, and blockers.

### `plan_adoption` {#plan_adoption}

```python title="signature"
async def plan_adoption(pool: Pool, tables: Sequence[type[Table]], *, adoption: AdoptionMap, schema: str | None = None, version: str | None = None, name: str = 'adopt', online: bool = True, allow_unmapped_drops: bool = False) -> AdoptionPlan: ...
```

Introspect live PG 18 catalog, validate `adoption`, and compile an assimilation plan.

### `render_phased_sql` {#render_phased_sql}

```python title="signature"
def render_phased_sql(adoption_plan: AdoptionPlan) -> str: ...
```

Render a reviewable 4-phase SQL blueprint for DBAs and AI agents.

### `scaffold_from_db` {#scaffold_from_db}

```python title="signature"
async def scaffold_from_db(pool: Pool, *, schema: str | None = None, adoption: AdoptionMap | None = None, type_tables: frozenset[str] = frozenset(), ignore_tables: frozenset[str] = frozenset(), mode: ScaffoldMode = 'assimilate', assimilate_enums: bool = False, modernize: bool = False, surrogate_pk: SurrogatePkType = 'bigint', emit_app: bool = True) -> ScaffoldResult: ...
```

Introspect live PostgreSQL and scaffold Python 3.15+ models (`assimilate` or `bind`).

### `scaffold_models` {#scaffold_models}

```python title="signature"
def scaffold_models(snapshot: SchemaSnapshot, *, adoption: AdoptionMap | None = None, type_table_rows: Mapping[str, Sequence[tuple[str, str]]] = {}, enum_types: Mapping[str, Sequence[str]] = frozendict(), mode: ScaffoldMode = 'assimilate', emit_app: bool = True) -> ScaffoldResult: ...
```

Generate Python 3.15+ `pg.Table` / `pg.TypeTable` code from a schema snapshot.

### `singularize_ident` {#singularize_ident}

```python title="signature"
def singularize_ident(snake: str) -> str: ...
```

Deterministically singularize the trailing token of a snake_case identifier.

### `snake_to_pascal` {#snake_to_pascal}

```python title="signature"
def snake_to_pascal(name: str) -> str: ...
```

Convert a `snake_case` table identifier to a PascalCase Python class name.

### `split_plan_phases` {#split_plan_phases}

```python title="signature"
def split_plan_phases(plan: MigrationPlan) -> ExternalPlanPhases: ...
```

Partition `plan.steps` into atomic TX DDL and autocommit/online post-commit steps.

### `suggest_adoption_map` {#suggest_adoption_map}

```python title="signature"
def suggest_adoption_map(snapshot: SchemaSnapshot, *, candidates: Sequence[TypeTableCandidate] = (), type_tables: frozenset[str] = frozenset(), ignore_tables: frozenset[str] = frozenset(), enum_types: Mapping[str, Sequence[str]] = frozendict(), modernize: bool = False, surrogate_pk: SurrogatePkType = 'bigint', mode: ScaffoldMode = 'assimilate') -> AdoptionMap: ...
```

Propose an `AdoptionMap` (`assimilate` normalizes names/PKs; `bind` keeps live schema).

### `sync_identity_from_max` {#sync_identity_from_max}

```python title="signature"
async def sync_identity_from_max(conn: Pool | Transaction, table: type[Table], column: str, *, schema: str | None = None) -> int: ...
```

Compute `MAX(column) + 1` via typed ORM and emit `ALTER COLUMN ... RESTART WITH`.

### `validate_adoption_map` {#validate_adoption_map}

```python title="signature"
def validate_adoption_map(live: SchemaSnapshot, desired: SchemaSnapshot, adoption: AdoptionMap, *, allow_unmapped_drops: bool = False) -> None: ...
```

Strictly verify bijection, live existence, and zero-implicit-drop invariants.

## Catalog Introspection Models

### `CheckSnapshot` {#CheckSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot:
    name: str
    expr_sql: str
    validated: bool = True
```

CheckSnapshot(*, name: str, expr_sql: str, validated: bool = True)

### `ColumnSnapshot` {#ColumnSnapshot}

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
```

ColumnSnapshot(*, name: str, pg_type: str, nullable: bool = False, not_null_constraint: str | None = None, not_null_validated: bool = True, primary_key: bool = False, identity: bool = False, default_sql: str | None = None, generated_expr: str | None = None, generated_stored: bool = False)

### `DriftItem` {#DriftItem}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str
    detail: str
```

DriftItem(*, kind: str, table: str, detail: str)

### `DriftReport` {#DriftReport}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...]
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()
```

DriftReport(*, schema: str, items: tuple[pgdorm.migrate._catalog._models.DriftItem, ...], invalid_indexes: tuple[tuple[str, str], ...] = (), unvalidated_constraints: tuple[tuple[str, str], ...] = ())

### `FkSnapshot` {#FkSnapshot}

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

FkSnapshot(*, name: str, columns: tuple[str, ...], ref_schema: str | None = None, ref_table: str, ref_columns: tuple[str, ...], on_delete: str | None = None, validated: bool = True, deferrable: bool = False, initially_deferred: bool = False)

### `HazardLevel` {#HazardLevel}

```python title="signature"
class HazardLevel(IntEnum):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4
```

Enum where members are also (and must be) ints

### `IndexSnapshot` {#IndexSnapshot}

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

IndexSnapshot(*, name: str, columns: tuple[str, ...], column_orders: tuple[str, ...] = (), unique: bool = False, where_sql: str | None = None, valid: bool = True)

### `LockMode` {#LockMode}

```python title="signature"
class LockMode(IntEnum):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5
```

Enum where members are also (and must be) ints

### `MigrationEventTypeEnum` {#MigrationEventTypeEnum}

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

Enum where members are also (and must be) ints

### `MigrationHazard` {#MigrationHazard}

```python title="signature"
MigrationHazard: object
```

MigrationHazard(*, level: pgdorm.migrate._catalog._models.HazardLevel, code: str, table: str | None = None, message: str, suggestion: str | None = None)

### `MigrationModeEnum` {#MigrationModeEnum}

```python title="signature"
class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3
```

Enum where members are also (and must be) ints

### `MigrationStatusEnum` {#MigrationStatusEnum}

```python title="signature"
class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3
    ROLLED_BACK = 4
```

Enum where members are also (and must be) ints

### `MigrationStep` {#MigrationStep}

```python title="signature"
MigrationStep: object
```

MigrationStep(*, action: StepAction, description: str, op_kind: str, target_table: str | None = None, transactional: bool = True, separate_tx: bool = False, lock_mode: pgdorm.migrate._catalog._models.LockMode = <LockMode.NONE: 1>, hazard_level: pgdorm.migrate._catalog._models.HazardLevel = <HazardLevel.SAFE: 1>, retry_on_lock_timeout: bool = False)

### `PartitionSnapshot` {#PartitionSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: str
    columns: tuple[str, ...]
```

PartitionSnapshot(*, strategy: str, columns: tuple[str, ...])

### `PgAttrdef` {#PgAttrdef}

```python title="signature"
class PgAttrdef(Table): ...
```

Read-only ORM model for `pg_catalog.pg_attrdef`.

### `PgAttribute` {#PgAttribute}

```python title="signature"
class PgAttribute(Table): ...
```

Read-only ORM model for `pg_catalog.pg_attribute`.

### `PgClass` {#PgClass}

```python title="signature"
class PgClass(Table): ...
```

Read-only ORM model for `pg_catalog.pg_class`.

### `PgConstraint` {#PgConstraint}

```python title="signature"
class PgConstraint(Table): ...
```

Read-only ORM model for `pg_catalog.pg_constraint`.

### `PgExtension` {#PgExtension}

```python title="signature"
class PgExtension(Table): ...
```

Read-only ORM model for `pg_catalog.pg_extension`.

### `PgIndex` {#PgIndex}

```python title="signature"
class PgIndex(Table): ...
```

Read-only ORM model for `pg_catalog.pg_index`.

### `PgIndexes` {#PgIndexes}

```python title="signature"
class PgIndexes(Table): ...
```

Read-only ORM model for `pg_catalog.pg_indexes`.

### `PgNamespace` {#PgNamespace}

```python title="signature"
class PgNamespace(Table): ...
```

Read-only ORM model for `pg_catalog.pg_namespace`.

### `PgTables` {#PgTables}

```python title="signature"
class PgTables(Table): ...
```

Read-only ORM model for `pg_catalog.pg_tables`.

### `PgType` {#PgType}

```python title="signature"
class PgType(Table): ...
```

Read-only ORM model for `pg_catalog.pg_type`.

### `SchemaSnapshot` {#SchemaSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]
    view_dependencies: tuple[ViewDependencySnapshot, ...] = ()
```

SchemaSnapshot(*, schema: str, tables: collections.abc.Mapping[str, pgdorm.migrate._catalog._models.TableSnapshot], view_dependencies: tuple[pgdorm.migrate._catalog._view_deps.ViewDependencySnapshot, ...] = ())

### `TableSnapshot` {#TableSnapshot}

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

TableSnapshot(*, name: str, schema: str | None = None, columns: tuple[pgdorm.migrate._catalog._models.ColumnSnapshot, ...], primary_key_columns: tuple[str, ...] = (), primary_key_name: str | None = None, foreign_keys: tuple[pgdorm.migrate._catalog._models.FkSnapshot, ...] = (), unique_constraints: tuple[pgdorm.migrate._catalog._models.UniqueSnapshot, ...] = (), checks: tuple[pgdorm.migrate._catalog._models.CheckSnapshot, ...] = (), temporal_constraints: tuple[pgdorm.migrate._catalog._models.TemporalSnapshot, ...] = (), indexes: tuple[pgdorm.migrate._catalog._models.IndexSnapshot, ...] = (), unmanaged_indexes: tuple[pgdorm.migrate._catalog._models.UnmanagedIndexSnapshot, ...] = (), preserved_constraints: tuple[str, ...] = (), partition_by: pgdorm.migrate._catalog._models.PartitionSnapshot | None = None, type_seeds: tuple[tuple[str, str], ...] = ())

### `TemporalSnapshot` {#TemporalSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool
```

TemporalSnapshot(*, name: str, columns: tuple[str, ...], range_column: str, is_primary_key: bool)

### `UniqueSnapshot` {#UniqueSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot:
    name: str
    columns: tuple[str, ...]
```

UniqueSnapshot(*, name: str, columns: tuple[str, ...])

### `UnmanagedIndexSnapshot` {#UnmanagedIndexSnapshot}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot:
    name: str
    access_method: str
    indexdef: str
    reason: str
```

Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE).

### `canonicalize_snapshot_with_pg` {#canonicalize_snapshot_with_pg}

```python title="signature"
async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot: ...
```

Canonicalize CHECK/DEFAULT/generated expressions via PG 18 inside a rolled-back temp tx.

### `introspect_schema` {#introspect_schema}

```python title="signature"
async def introspect_schema(conn: Pool | Transaction, schema: str, *, ignore_tables: frozenset[str] = frozenset(), type_tables: Sequence[type[Table]] = ()) -> SchemaSnapshot: ...
```

Introspect live PG 18+ `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries.

### `snapshot_from_tables` {#snapshot_from_tables}

```python title="signature"
def snapshot_from_tables(*tables: type[Table], schema: str) -> SchemaSnapshot: ...
```

Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection.

## Migration Ledger & Constants

### `HazardLevelType` {#HazardLevelType}

```python title="signature"
class HazardLevelType(TypeTable): ...
```

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `LockModeType` {#LockModeType}

```python title="signature"
class LockModeType(TypeTable): ...
```

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationEventRecord` {#MigrationEventRecord}

```python title="signature"
class MigrationEventRecord(Table): ...
```

Immutable append-only migration audit event in `_pgdorm.migration_event`.

### `MigrationEventType` {#MigrationEventType}

```python title="signature"
class MigrationEventType(TypeTable): ...
```

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationMode` {#MigrationMode}

```python title="signature"
class MigrationMode(TypeTable): ...
```

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationRecord` {#MigrationRecord}

```python title="signature"
class MigrationRecord(Table): ...
```

Persisted migration execution record in `_pgdorm.migration`.

### `MigrationStatus` {#MigrationStatus}

```python title="signature"
class MigrationStatus(TypeTable): ...
```

Lookup table base class backed by a Python Enum (enforces unique `code` column).

### `MigrationStepRecord` {#MigrationStepRecord}

```python title="signature"
class MigrationStepRecord(Table): ...
```

Persisted per-step DDL/Python execution row in `_pgdorm.migration_step`.

## Migration Exceptions

### `AdoptionTargetError` {#AdoptionTargetError}

```python title="signature"
class AdoptionTargetError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.

### `ChecksumMismatchError` {#ChecksumMismatchError}

```python title="signature"
class ChecksumMismatchError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.

### `DriftError` {#DriftError}

```python title="signature"
class DriftError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.

### `HistoryDivergenceError` {#HistoryDivergenceError}

```python title="signature"
class HistoryDivergenceError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.

### `MigrationError` {#MigrationError}

```python title="signature"
class MigrationError(PgdormError, RuntimeError): ...
```

Base exception for all Python-side pgdorm errors.

### `MigrationLockError` {#MigrationLockError}

```python title="signature"
class MigrationLockError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.

### `UnsafeMigrationError` {#UnsafeMigrationError}

```python title="signature"
class UnsafeMigrationError(MigrationError): ...
```

Base exception for all Python-side pgdorm errors.
