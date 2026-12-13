# Migrations: Operations & Escape Hatches

All typed `MigrationOp` dataclasses, helper constructors, and brownfield `legacy_*` SQL expression escape hatches. See [Renovations Ch. 2 — Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md) and [Porting Existing Apps](../guide/porting-existing-apps.md).

---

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

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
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

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

AddColumn(*, table: str, column: pgdorm.migrate._catalog._models.ColumnSnapshot)

### `AddColumnIdentity` {#AddColumnIdentity}

<!-- dorm:sig pgdorm.migrate:AddColumnIdentity -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AddColumnIdentity(_ColumnOp):
    op_kind: ClassVar[str] = "add_column_identity"
    table: str
    column: str
    seq_options: IdentitySeqOptions | None = None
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
    schema: str | None = None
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
class AlterColumnExpression(_ColumnOp):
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
class AlterColumnType(_ColumnOp):
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    old_type: str | None = None
    new_type: str
    using_sql: str | None = None
```
<!-- /dorm:sig -->

AlterColumnType(*, table: str, column: str, old_type: str | None = None, new_type: str, using_sql: str | None = None)

### `AlterConstraintEnforced` {#AlterConstraintEnforced}

<!-- dorm:sig pgdorm.migrate:AlterConstraintEnforced -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AlterConstraintEnforced(_TableOp):
    op_kind: ClassVar[str] = "alter_constraint_enforced"
    table: str
    name: str
    enforced: bool
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md)
<!-- /dorm:sig -->

AlterConstraintEnforced(*, table: str, name: str, enforced: bool)

### `AnalyzeTable` {#AnalyzeTable}

<!-- dorm:sig pgdorm.migrate:AnalyzeTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AnalyzeTable(_TableOp):
    op_kind: ClassVar[str] = "analyze_table"
    table: str
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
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

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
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
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: str = "ALL"
    permissive: bool = True
    roles: tuple[str, ...] = ()
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

CreateTable(*, table: pgdorm.migrate._catalog._models.TableSnapshot, defer_fks: tuple[str, ...] = ())

### `DisableRls` {#DisableRls}

<!-- dorm:sig pgdorm.migrate:DisableRls -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DisableRls(_TableOp):
    op_kind: ClassVar[str] = "disable_rls"
    table: str
    disable: bool = True
    no_force: bool = True
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Disable row-level security (`ALTER TABLE ... NO FORCE ROW LEVEL SECURITY` / `DISABLE ROW LEVEL SECURITY`); emitted automatically when reversing `EnableRls` (`HazardLevel.BREAKING`).

### `DropColumn` {#DropColumn}

<!-- dorm:sig pgdorm.migrate:DropColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumn(_ColumnOp):
    op_kind: ClassVar[str] = "drop_column"
    table: str
    column: str
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

DropColumn(*, table: str, column: str)

### `DropColumnDefault` {#DropColumnDefault}

<!-- dorm:sig pgdorm.migrate:DropColumnDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropColumnDefault(_ColumnOp):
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
class DropColumnIdentity(_ColumnOp):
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
    schema: str | None = None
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
class DropNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropNotNull(*, table: str, column: str)

### `DropPolicy` {#DropPolicy}

<!-- dorm:sig pgdorm.migrate:DropPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropPolicy(_TableOp):
    op_kind: ClassVar[str] = "drop_policy"
    table: str
    name: str
    if_exists: bool = True
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Drop a PostgreSQL RLS policy (`DROP POLICY [IF EXISTS] <name> ON <table>`); emitted automatically when reversing `CreatePolicy` (`HazardLevel.BREAKING`, itself irreversible).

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
    schema: str | None = None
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

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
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

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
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

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md)
<!-- /dorm:sig -->

Schema grant scope accepted by `GrantSchema(...)` (`pgm.enums.GrantScope`).

### `Migration` {#Migration}

<!-- dorm:sig pgdorm.migrate:Migration -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · +3 more
<!-- /dorm:sig -->

Pure immutable migration value (no subclassing ceremony required). Exposes `.checksum` (deterministic MD5 `UUID` over `(version, ops)`), `.to_dict()` / `.from_dict(..., verify_checksum=True)`, and `.to_json()` / `.from_json(..., verify_checksum=True)` for tamper-sealed structural JSON manifests.

### `MigrationApp` {#MigrationApp}

<!-- dorm:sig pgdorm.migrate:MigrationApp -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    registry: Registry | FrozenRegistry | None = field(
        default=None, kw_only=False, repr=False, compare=False
    )
    tables: tuple[AnyTable, ...] = ()
    schemas: Sequence[str] = ()
    views: tuple[type[View], ...] = ()
    routines: tuple[RoutineSpec, ...] = ()
    migrations: tuple[Migration, ...] = ()
    extensions: tuple[str, ...] = ()
    migrations_dir: str | Path = "migrations"
    schema: str = ""
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    comments: Mapping[str, str] = frozendict()
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`. Register versioned `.json` / `.py` revisions via `migrations=pgm.discover_migrations("migrations")`.

### `MigrationOp` {#MigrationOp}

<!-- dorm:sig pgdorm.migrate:MigrationOp -->
```python title="signature"
type MigrationOp = (
    CreateExtension
    | CreateSchema
    | DropSchema
    | DropSequence
    | CreateTable
    | DropTable
    | RenameTable
    | SetTablePersistence
    | SetComment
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
    | AlterConstraintEnforced
    | RestartIdentity
    | DropConstraint
    | RenameConstraint
    | ValidateConstraint
    | CreateIndex
    | DropIndex
    | RenameIndex
    | SyncTypeTable
    | BackfillEnumFk
    | AnalyzeTable
    | RepackTable
    | EnableRls
    | DisableRls
    | CreatePolicy
    | DropPolicy
    | GrantSchema
    | RevokeSchema
    | CreateOrReplaceFunction
    | DropFunction
    | CreateOrReplaceView
    | DropView
    | CreateMaterializedView
    | DropMaterializedView
    | CreateOrReplaceTrigger
    | DropTrigger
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
    title: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: UUID
    target_snapshot: SchemaSnapshot | None = None
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None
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
    schema: str | None = None
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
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
    schema: str | None = None
```
<!-- /dorm:sig -->

RenameTable(*, old_name: str, new_name: str)

### `RepackTable` {#RepackTable}

<!-- dorm:sig pgdorm.migrate:RepackTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RepackTable(_TableOp):
    op_kind: ClassVar[str] = "repack_table"
    table: str
    concurrently: bool = True
    using_index: str | None = None
    analyze: bool = True
    schema: str | None = None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

Online table repack (`REPACK [(CONCURRENTLY, ANALYZE)] <table> [USING INDEX <idx>]`). Both `concurrently=True` and `analyze=True` run outside a transaction block; `pg.doctor()` reports `REPACK (CONCURRENTLY)` readiness in `server_version`.

### `RestartIdentity` {#RestartIdentity}

<!-- dorm:sig pgdorm.migrate:RestartIdentity -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RestartIdentity(_ColumnOp):
    op_kind: ClassVar[str] = "restart_identity"
    table: str
    column: str
    start_with: int
```
<!-- /dorm:sig -->

RestartIdentity(*, table: str, column: str, start_with: int)

### `RevokeSchema` {#RevokeSchema}

<!-- dorm:sig pgdorm.migrate:RevokeSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RevokeSchema(_BaseOp):
    op_kind: ClassVar[str] = "revoke_schema"
    schema: str
    role: str
    scope: GrantScope = GrantScope.SCHEMA_USAGE
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Revoke schema privileges (`REVOKE USAGE ON SCHEMA`, `REVOKE ALL ON ALL TABLES IN SCHEMA`, or `REVOKE ALL ON ALL SEQUENCES IN SCHEMA`); symmetric inverse of `GrantSchema` (`HazardLevel.BREAKING`).

### `op_from_dict` {#op_from_dict}

<!-- dorm:sig pgdorm.migrate:op_from_dict -->
```python title="signature"
def op_from_dict(data: Mapping[str, JsonValue]) -> MigrationOp: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Deserialize a single structural JSON operation object (`{"op": "<op_kind>", ...}`) into its strongly typed `MigrationOp` dataclass. Rejects `run_python` and unknown or malformed fields with `MigrationError`.

### `RunPython` {#RunPython}

<!-- dorm:sig pgdorm.migrate:RunPython -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RunPython(_BaseOp):
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: PythonMigrationFn
    target_table: str | None = None
    reverse_fn: PythonMigrationFn | None = None
    atomic: bool = True
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

RunPython(*, name: str, fn: collections.abc.Callable[[pgdorm.runtime._executors.Transaction], collections.abc.Awaitable[None]], target_table: str | None = None)

### `SetColumnDefault` {#SetColumnDefault}

<!-- dorm:sig pgdorm.migrate:SetColumnDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetColumnDefault(_ColumnOp):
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
class SetNotNull(_ColumnOp):
    op_kind: ClassVar[str] = "set_not_null"
    table: str
    column: str
    constraint_name: str | None = None
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

SetNotNull(*, table: str, column: str, constraint_name: str | None = None)

### `SyncTypeTable` {#SyncTypeTable}

<!-- dorm:sig pgdorm.migrate:SyncTypeTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SyncTypeTable(_TableOp):
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    schema: str | None = None
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...]
    prune: bool = False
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

---

## Legacy Brownfield Expression Escape Hatches

Emitted by `scaffold_models()` only when an existing database `CHECK`, partial index `WHERE`, or `GENERATED ALWAYS AS (...)` expression cannot be represented as a typed `pg.Expr`.

### `legacy_check` {#legacy_check}

<!-- dorm:sig pgdorm.migrate:legacy_check -->
```python title="signature"
def legacy_check(expr_sql: str, *, enforced: bool = True) -> Check: ...
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL `CHECK` expression inside `@classmethod def __constraints__(cls)`.

### `legacy_where` {#legacy_where}

<!-- dorm:sig pgdorm.migrate:legacy_where -->
```python title="signature"
def legacy_where(expr_sql: str) -> LegacyWhere: ...
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL partial-index `WHERE` predicate for `pg.Index(..., where=pgm.legacy_where(...))`.

### `legacy_index_expr` {#legacy_index_expr}

<!-- dorm:sig pgdorm.migrate:legacy_index_expr -->
```python title="signature"
def legacy_index_expr(expr_sql: str) -> LegacyIndexExpr: ...
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL functional/expression index key (e.g., `pgm.legacy_index_expr("lower(code)")`) for `pg.Index(...)`.

### `legacy_generated` {#legacy_generated}

<!-- dorm:sig pgdorm.migrate:legacy_generated -->
```python title="signature"
def legacy_generated[T: PgValue](col: Col[T], expr_sql: str) -> Generated: ...
```

Used in: [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md)
<!-- /dorm:sig -->

Wraps a pre-existing brownfield PostgreSQL `GENERATED ALWAYS AS (...)` expression inside `@classmethod def __generated__(cls)`.

---


<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Snapshots & Diff](migrations-snapshots-and-diff.md) | [Migrations: Assimilation →](migrations-assimilation.md) |
<!-- /dorm:nav -->

## Rename & Legacy Routine Operations

### `RenameConstraint` {#RenameConstraint}

<!-- dorm:sig pgdorm.migrate:RenameConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameConstraint(_TableOp):
    op_kind: ClassVar[str] = "rename_constraint"
    table: str
    old_name: str
    new_name: str
```
<!-- /dorm:sig -->

Migration operation renaming an existing table constraint (`ALTER TABLE ... RENAME CONSTRAINT`).

### `RenameIndex` {#RenameIndex}

<!-- dorm:sig pgdorm.migrate:RenameIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RenameIndex(_TableOp):
    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str
```
<!-- /dorm:sig -->

Migration operation renaming an existing index (`ALTER INDEX ... RENAME TO`).

### `legacy_default` {#legacy_default}

<!-- dorm:sig pgdorm.migrate:legacy_default -->
```python title="signature"
def legacy_default(expr_sql: str) -> ServerDefault: ...
```
<!-- /dorm:sig -->

Preserve a legacy SQL default expression during schema assimilation.

### `LegacyRoutines` {#LegacyRoutines}

<!-- dorm:sig pgdorm.typing:LegacyRoutines -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyRoutines:
    path: Path
    sql: str
    checksum: str
    depends_on: tuple[tuple[str, str], ...]
    check: RoutineCheck
```
<!-- /dorm:sig -->

Managed legacy SQL/PLpgSQL routine file tracked by SHA-256 checksum with optional `plpgsql_check` verification.

### `legacy_routines` {#legacy_routines}

<!-- dorm:sig pgdorm.migrate:legacy_routines -->
```python title="signature"
def legacy_routines(
    path: str | Path,
    *,
    depends_on: Sequence[type[Table]] = (),
    check: RoutineCheck = RoutineCheck.PLPGSQL_CHECK,
) -> LegacyRoutines: ...
```
<!-- /dorm:sig -->

Load a legacy SQL/PLpgSQL routine file into a `LegacyRoutines` carrier for `MigrationApp.routines`.

## Programmable Object & Sequence Operations

### `CreateOrReplaceFunction` {#CreateOrReplaceFunction}

<!-- dorm:sig pgdorm.migrate:CreateOrReplaceFunction -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceFunction(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_function"
    schema: str
    name: str
    identity_args: str = ""
    definition: str
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Create or replace a PostgreSQL function with SHA-256 body diffing.

### `DropFunction` {#DropFunction}

<!-- dorm:sig pgdorm.migrate:DropFunction -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropFunction(_DropObjOp):
    op_kind: ClassVar[str] = "drop_function"
    schema: str
    name: str
    identity_args: str = ""
    if_exists: bool = True
    cascade: bool = False
```
<!-- /dorm:sig -->

Drop a PostgreSQL function by schema, name, and identity argument signature.

### `CreateOrReplaceView` {#CreateOrReplaceView}

<!-- dorm:sig pgdorm.migrate:CreateOrReplaceView -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceView(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_view"
    schema: str
    name: str
    definition: str
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Create or replace a PostgreSQL view with SHA-256 body diffing.

### `DropView` {#DropView}

<!-- dorm:sig pgdorm.migrate:DropView -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropView(_DropObjOp):
    op_kind: ClassVar[str] = "drop_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False
```
<!-- /dorm:sig -->

Drop a PostgreSQL view.

### `CreateMaterializedView` {#CreateMaterializedView}

<!-- dorm:sig pgdorm.migrate:CreateMaterializedView -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateMaterializedView(_CreateObjOp):
    op_kind: ClassVar[str] = "create_materialized_view"
    schema: str
    name: str
    definition: str
    with_data: bool = True
    if_not_exists: bool = False
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Create a PostgreSQL materialized view with SHA-256 body diffing.

### `DropMaterializedView` {#DropMaterializedView}

<!-- dorm:sig pgdorm.migrate:DropMaterializedView -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropMaterializedView(_DropObjOp):
    op_kind: ClassVar[str] = "drop_materialized_view"
    schema: str
    name: str
    if_exists: bool = True
    cascade: bool = False
```
<!-- /dorm:sig -->

Drop a PostgreSQL materialized view.

### `CreateOrReplaceTrigger` {#CreateOrReplaceTrigger}

<!-- dorm:sig pgdorm.migrate:CreateOrReplaceTrigger -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateOrReplaceTrigger(_CreateObjOp):
    op_kind: ClassVar[str] = "create_or_replace_trigger"
    schema: str
    table: str
    name: str
    definition: str
    body_sha256: str = ""
```
<!-- /dorm:sig -->

Create or replace a PostgreSQL trigger on a table with SHA-256 body diffing.

### `DropTrigger` {#DropTrigger}

<!-- dorm:sig pgdorm.migrate:DropTrigger -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropTrigger(_DropObjOp):
    op_kind: ClassVar[str] = "drop_trigger"
    schema: str
    table: str
    name: str
    if_exists: bool = True
    cascade: bool = False
```
<!-- /dorm:sig -->

Drop a PostgreSQL trigger from a table.

### `DropSequence` {#DropSequence}

<!-- dorm:sig pgdorm.migrate:DropSequence -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropSequence(_BaseOp):
    op_kind: ClassVar[str] = "drop_sequence"
    name: str
    seq_schema: str | None = None
    table: str | None = None
    column: str | None = None
    if_exists: bool = True
```
<!-- /dorm:sig -->

Drop an orphaned PostgreSQL sequence.
