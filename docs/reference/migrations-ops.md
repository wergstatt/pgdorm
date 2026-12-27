# Migrations: Operations & Escape Hatches

All typed `MigrationOp` dataclasses, helper constructors, and brownfield `legacy_*` SQL expression escape hatches. See [Renovations Ch. 2 — Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md) and [Porting Existing Apps](../guide/porting-existing-apps.md).

---

## Migration Operations (`MigrationOp`)

### `AddCheck` {#AddCheck}

<!-- dorm:sig pgdorm.migrate:AddCheck -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddCheck:
    def __init__(
        self, *, table: TableRef, check: CheckSnapshot | Check, name: str | None = None
    ) -> None: ...
    op_kind: ClassVar[str] = "add_check"
    table: str
    check: CheckSnapshot
    name: str | None = None
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

AddCheck(*, table: str, check: pgdorm.migrate._catalog._models.CheckSnapshot)

### `AddColumn` {#AddColumn}

<!-- dorm:sig pgdorm.migrate:AddColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddColumn:
    def __init__(self, *, table: TableRef, column: ColumnSnapshot) -> None: ...
    op_kind: ClassVar[str] = "add_column"
    table: str
    column: ColumnSnapshot
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

AddColumn(*, table: str, column: pgdorm.migrate._catalog._models.ColumnSnapshot)

### `AddExclude` {#AddExclude}

<!-- dorm:sig pgdorm.migrate:AddExclude -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddExclude:
    def __init__(
        self, *, table: TableRef, exclude: ExcludeSnapshot | Exclude, name: str | None = None
    ) -> None: ...
    op_kind: ClassVar[str] = "add_exclude"
    table: str
    exclude: ExcludeSnapshot
    name: str | None = None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Adds a PostgreSQL `EXCLUDE USING <method> (...)` constraint described by an `ExcludeSnapshot` to an existing table.

### `AddForeignKey` {#AddForeignKey}

<!-- dorm:sig pgdorm.migrate:AddForeignKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddForeignKey:
    def __init__(self, *, table: TableRef, fk: FkSnapshot, schema: str | None = None) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddPrimaryKey:
    def __init__(self, *, table: TableRef, name: str, columns: Sequence[ColRef]) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddTemporalConstraint:
    def __init__(self, *, table: TableRef, temporal: TemporalSnapshot) -> None: ...
    op_kind: ClassVar[str] = "add_temporal_constraint"
    table: str
    temporal: TemporalSnapshot
```
<!-- /dorm:sig -->

AddTemporalConstraint(*, table: str, temporal: pgdorm.migrate._catalog._models.TemporalSnapshot)

### `AddUnique` {#AddUnique}

<!-- dorm:sig pgdorm.migrate:AddUnique -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AddUnique:
    def __init__(
        self,
        *,
        table: TableRef,
        unique: UniqueSnapshot | Unique,
        name: str | None = None,
        using_index: str | None = None,
        transactional_only: bool = False,
    ) -> None: ...
    op_kind: ClassVar[str] = "add_unique"
    table: str
    unique: UniqueSnapshot
    name: str | None = None
    using_index: str | None = None
    transactional_only: bool = False
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

AddUnique(*, table: str, unique: pgdorm.migrate._catalog._models.UniqueSnapshot, transactional_only: bool = False)

### `AlterColumnExpression` {#AlterColumnExpression}

<!-- dorm:sig pgdorm.migrate:AlterColumnExpression -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnExpression:
    def __init__(
        self,
        *,
        table: TableRef,
        column: ColRef,
        new_expr: str,
        old_expr: str | None = None,
        stored: bool = False,
    ) -> None: ...
    op_kind: ClassVar[str] = "alter_column_expression"
    table: str
    column: str
    new_expr: str
    old_expr: str | None = None
    stored: bool = False
```
<!-- /dorm:sig -->

AlterColumnExpression(*, table: str, column: str, old_expr: str | None = None, new_expr: str, stored: bool = False)

### `AlterColumnType` {#AlterColumnType}

<!-- dorm:sig pgdorm.migrate:AlterColumnType -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterColumnType:
    def __init__(
        self,
        *,
        table: TableRef,
        column: ColRef,
        new_type: str,
        old_type: str | None = None,
        using_sql: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "alter_column_type"
    table: str
    column: str
    new_type: str
    old_type: str | None = None
    using_sql: str | None = None
```
<!-- /dorm:sig -->

AlterColumnType(*, table: str, column: str, old_type: str | None = None, new_type: str, using_sql: str | None = None)

### `AlterConstraintEnforced` {#AlterConstraintEnforced}

<!-- dorm:sig pgdorm.migrate:AlterConstraintEnforced -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterConstraintEnforced:
    def __init__(self, *, table: TableRef, name: str, enforced: bool) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AnalyzeTable:
    def __init__(self, *, table: TableRef) -> None: ...
    op_kind: ClassVar[str] = "analyze_table"
    table: str
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

AnalyzeTable(*, table: str)

### `CreateIndex` {#CreateIndex}

<!-- dorm:sig pgdorm.migrate:CreateIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateIndex:
    def __init__(
        self,
        *,
        table: TableRef,
        index: IndexSnapshot | Index,
        name: str | None = None,
        partitioned: bool = False,
    ) -> None: ...
    op_kind: ClassVar[str] = "create_index"
    table: str
    index: IndexSnapshot
    name: str | None = None
    partitioned: bool = False
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

CreateIndex(*, table: str, index: pgdorm.migrate._catalog._models.IndexSnapshot, partitioned: bool = False)

### `CreatePolicy` {#CreatePolicy}

<!-- dorm:sig pgdorm.migrate:CreatePolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreatePolicy:
    def __init__(
        self,
        *,
        table: TableRef,
        policy: PolicySnapshot | Policy | None = None,
        name: str | None = None,
        permissive: bool | None = None,
        cmd: PolicyCmd | str | None = None,
        roles: Sequence[RoleRef] | None = None,
        using: Expr | BoolPredicate | None = None,
        with_check: Expr | BoolPredicate | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "create_policy"
    table: str
    policy: PolicySnapshot
    name: str
    permissive: bool
    cmd: PolicyCmd
    roles: tuple[str, ...]
    using: None = None
    with_check: None = None
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

CreatePolicy(*, table: str, name: str, using_sql: str, with_check_sql: str | None = None)

### `CreateCollation` {#CreateCollation}

<!-- dorm:sig pgdorm.migrate:CreateCollation -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollation:
    op_kind: ClassVar[str] = "create_collation"
    name: str
    locale: str
    schema: str | None = None
    provider: CollationProvider = CollationProvider.ICU
    deterministic: bool = True
    if_not_exists: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Creates a PostgreSQL collation (such as a deterministic or natural-sort ICU collation). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `PartitionSpec` {#PartitionSpec}

<!-- dorm:sig pgdorm.migrate:PartitionSpec -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSpec:
    name: str
    for_values: str | None = None
    is_default: bool = False
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Serializable child-partition specification (`name`, `for_values`, `is_default`, plus `PartitionSpec.from_bounds(...)`) passed to `CreatePartitions`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `CreatePartitions` {#CreatePartitions}

<!-- dorm:sig pgdorm.migrate:CreatePartitions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreatePartitions:
    def __init__(
        self,
        *,
        table: TableRef,
        partitions: Sequence[PartitionEntry],
        schema: str | None = None,
        if_not_exists: bool = True,
    ) -> None: ...
    op_kind: ClassVar[str] = "create_partitions"
    table: str
    partitions: tuple[PartitionSpec, ...]
    schema: str | None = None
    if_not_exists: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Declarative migration operation creating one or more child partitions (`CREATE TABLE [IF NOT EXISTS] <name> PARTITION OF <parent> ...`) on a partitioned table. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `CreateAppendOnlyTrigger` {#CreateAppendOnlyTrigger}

<!-- dorm:sig pgdorm.migrate:CreateAppendOnlyTrigger -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateAppendOnlyTrigger:
    def __init__(
        self,
        *,
        table: TableRef,
        schema: str | None = None,
        name: str | None = None,
        function_name: str | None = None,
        message: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "create_append_only_trigger"
    table: str
    schema: str | None = None
    name: str = ""
    function_name: str = ""
    message: str | None = None
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Declarative migration operation installing a `BEFORE UPDATE OR DELETE` immutability guard function and trigger on an append-only table (zero raw SQL strings). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `CreateExtension` {#CreateExtension}

<!-- dorm:sig pgdorm.migrate:CreateExtension -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateExtension:
    op_kind: ClassVar[str] = "create_extension"
    name: str
    schema: str = "public"
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Installs a database-wide extension the schema needs, with `CREATE EXTENSION IF NOT EXISTS ... WITH SCHEMA "public"`. You rarely write it yourself: `snapshot_from_tables()` records the extensions your models need (today `btree_gist`, for `WITHOUT OVERLAPS` keys that include a scalar column), and `diff_snapshots()` plans this op ahead of the tables that depend on it. `pool.create_all()` installs the same extensions. pgdorm never drops an extension, because other schemas in the database may rely on it; `check_drift()` reports a required extension that has gone missing.

### `CreateSchema` {#CreateSchema}

<!-- dorm:sig pgdorm.migrate:CreateSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CreateSchema:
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
class CreateTable:
    op_kind: ClassVar[str] = "create_table"
    table: TableSnapshot
    defer_fks: tuple[str, ...] = ()
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

CreateTable(*, table: pgdorm.migrate._catalog._models.TableSnapshot, defer_fks: tuple[str, ...] = ())

### `DisableRls` {#DisableRls}

<!-- dorm:sig pgdorm.migrate:DisableRls -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DisableRls:
    def __init__(self, *, table: TableRef, no_force: bool = True) -> None: ...
    op_kind: ClassVar[str] = "disable_rls"
    table: str
    no_force: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Disable row-level security (`ALTER TABLE ... NO FORCE ROW LEVEL SECURITY` / `DISABLE ROW LEVEL SECURITY`); emitted automatically when reversing `EnableRls` (`HazardLevel.BREAKING`).

### `DropCollation` {#DropCollation}

<!-- dorm:sig pgdorm.migrate:DropCollation -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropCollation:
    op_kind: ClassVar[str] = "drop_collation"
    name: str
    schema: str | None = None
    if_exists: bool = True
    cascade: bool = False
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Drops a PostgreSQL collation (supports `if_exists=True` and `cascade=True`). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `DropColumn` {#DropColumn}

<!-- dorm:sig pgdorm.migrate:DropColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumn:
    def __init__(self, *, table: TableRef, column: ColRef) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropColumnDefault:
    def __init__(self, *, table: TableRef, column: ColRef) -> None: ...
    op_kind: ClassVar[str] = "drop_column_default"
    table: str
    column: str
```
<!-- /dorm:sig -->

DropColumnDefault(*, table: str, column: str)

### `DropConstraint` {#DropConstraint}

<!-- dorm:sig pgdorm.migrate:DropConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropConstraint:
    def __init__(
        self,
        *,
        table: TableRef,
        name: str,
        schema: str | None = None,
        constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN,
    ) -> None: ...
    op_kind: ClassVar[str] = "drop_constraint"
    table: str
    name: str
    schema: str | None = None
    constraint_kind: ConstraintKind = ConstraintKind.UNKNOWN
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

DropConstraint(*, table: str, name: str, constraint_kind: Literal['fk', 'pk', 'unique', 'check', 'temporal', 'unknown'] = 'unknown')

### `DropIndex` {#DropIndex}

<!-- dorm:sig pgdorm.migrate:DropIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropIndex:
    def __init__(self, *, table: TableRef, name: str, partitioned: bool = False) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropNotNull:
    def __init__(self, *, table: TableRef, column: ColRef) -> None: ...
    op_kind: ClassVar[str] = "drop_not_null"
    table: str
    column: str
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

DropNotNull(*, table: str, column: str)

### `DropPolicy` {#DropPolicy}

<!-- dorm:sig pgdorm.migrate:DropPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropPolicy:
    def __init__(self, *, table: TableRef, name: str, if_exists: bool = True) -> None: ...
    op_kind: ClassVar[str] = "drop_policy"
    table: str
    name: str
    if_exists: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Drop a PostgreSQL RLS policy (`DROP POLICY [IF EXISTS] <name> ON <table>`); emitted automatically when reversing `CreatePolicy` (`HazardLevel.BREAKING`, itself irreversible).

### `DropAppendOnlyTrigger` {#DropAppendOnlyTrigger}

<!-- dorm:sig pgdorm.migrate:DropAppendOnlyTrigger -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropAppendOnlyTrigger:
    def __init__(
        self,
        *,
        table: TableRef,
        schema: str | None = None,
        name: str | None = None,
        function_name: str | None = None,
        if_exists: bool = True,
    ) -> None: ...
    op_kind: ClassVar[str] = "drop_append_only_trigger"
    table: str
    schema: str | None = None
    name: str = ""
    function_name: str = ""
    if_exists: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Declarative migration operation removing an append-only guard trigger and its backing function created by `CreateAppendOnlyTrigger`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `DropSchema` {#DropSchema}

<!-- dorm:sig pgdorm.migrate:DropSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DropSchema:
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropTable:
    def __init__(
        self, *, table: TableRef, schema: str | None = None, cascade: bool = False
    ) -> None: ...
    op_kind: ClassVar[str] = "drop_table"
    table: str
    schema: str | None = None
    cascade: bool = False
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

DropTable(*, table: str, cascade: bool = False)

### `EnableRls` {#EnableRls}

<!-- dorm:sig pgdorm.migrate:EnableRls -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class EnableRls:
    def __init__(self, *, table: TableRef, force: bool = False) -> None: ...
    op_kind: ClassVar[str] = "enable_rls"
    table: str
    force: bool = False
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

EnableRls(*, table: TableRef, force: bool = True)

### `ForceRls` {#ForceRls}

<!-- dorm:sig pgdorm.migrate:ForceRls -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ForceRls:
    def __init__(self, *, table: TableRef, force: bool = True) -> None: ...
    op_kind: ClassVar[str] = "force_rls"
    table: str
    force: bool = True
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Toggles `FORCE ROW LEVEL SECURITY` / `NO FORCE ROW LEVEL SECURITY` on a table (accepts a typed `pgd.Table` / `pgd.TypeTable` class or table name string). See [Multi-Tenancy & RLS](../story/14_multitenancy_rls.md).

### `Migration` {#Migration}

<!-- dorm:sig pgdorm.migrate:Migration -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class Migration:
    def __init__(
        self,
        *,
        version: str,
        title: str,
        ops: Sequence[PlanOp] = (),
        before_snapshot_hash: str | None = None,
        after_snapshot_hash: str | None = None,
    ) -> None: ...
    version: str
    title: str
    ops: tuple[PlanOp, ...] = ()
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +3 more
<!-- /dorm:sig -->

Pure immutable migration value (no subclassing ceremony required). Exposes `.checksum` (deterministic MD5 `UUID` over `(version, ops)`), `.to_dict()` / `.from_dict(..., verify_checksum=True)`, and `.to_json()` / `.from_json(..., verify_checksum=True)` for tamper-sealed structural JSON manifests.

### `MigrationApp` {#MigrationApp}

<!-- dorm:sig pgdorm.migrate:MigrationApp -->
```python title="signature"
class MigrationApp:
    @property
    def migrations_path(self) -> Path | None: ...
    @property
    def online(self) -> bool: ...
    @property
    def ignore_tables(self) -> frozenset[str]: ...
    @property
    def lock_policy(self) -> LockPolicy: ...
    def resolve_migrations(self, migrations_dir: Path | str | None = None) -> tuple[Migration, ...]: ...
    def plan_offline(
        self,
        *,
        title: str = "migration",
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | str | None = None,
        from_empty: bool = False,
        online: bool | None = None,
        renames: Sequence[str] = (),
        rename_tables: Sequence[str] = (),
    ) -> MigrationPlan: ...
    async def plan(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        title: str = "migration",
        policy: MigrationPolicy | None = None,
    ) -> MigrationPlan: ...
    async def sync(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        title: str = "sync",
        policy: MigrationPolicy | None = None,
    ) -> MigrationRecord | None: ...
    async def upgrade(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | str | None = None,
        target_version: str | None = None,
        policy: MigrationPolicy | None = None,
    ) -> list[MigrationRecord]: ...
    async def plan_upgrade(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | str | None = None,
        to: str | None = None,
        target_version: str | None = None,
        policy: MigrationPolicy | None = None,
    ) -> UpgradeDryRunPlan: ...
    async def check_drift(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        ignore_tables: frozenset[str] = frozenset(),
    ) -> DriftReport: ...
    async def baseline(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        as_of: str | Migration | None = None,
        title: str = "baseline",
        policy: MigrationPolicy | None = None,
    ) -> MigrationRecord: ...
    async def adopt(
        self,
        pool: Pool,
        *,
        source: str,
        schema: str | None = None,
        options: AdoptOptions | None = None,
    ) -> AdoptResult: ...
    async def history(self, pool: ReadPool, *, schema: str | None = None) -> list[MigrationRecord]: ...
    async def adopted(
        self, pool: ReadPool, *, schema: str | None = None
    ) -> list[LegacyMigrationRecord]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`. Register versioned `.py` revisions via `migrations=pgdm.discover_migrations("migrations")` or let `app.resolve_migrations(migrations_dir=...)` fall back cleanly from an explicit directory override to `app.migrations` and then `app.migrations_dir`. `migrations=` accepts only code-defined `pgdm.Migration` values and raises `TypeError` if passed persisted `MigrationRecord` rows (such as those returned by `baseline_schema()` or `sync_schema()`). Pass `ignore_tables=frozenset(...)` to exclude unmanaged tables from `plan`, `sync`, and `drift`.

### `MigrationOp` {#MigrationOp}

<!-- dorm:sig pgdorm.migrate:MigrationOp -->
```python title="signature"
type MigrationOp = (
    CreateSchema
    | DropSchema
    | CreateTable
    | DropTable
    | RenameTable
    | AddColumn
    | DropColumn
    | RenameColumn
    | AlterColumnType
    | AlterColumnExpression
    | SetColumnDefault
    | DropColumnDefault
    | SetNotNull
    | DropNotNull
    | AddPrimaryKey
    | AddForeignKey
    | AddUnique
    | AddCheck
    | AddExclude
    | AddTemporalConstraint
    | DropConstraint
    | RenameConstraint
    | ValidateConstraint
    | AlterConstraintEnforced
    | CreateIndex
    | DropIndex
    | RenameIndex
    | ReindexIndex
    | RepackTable
    | CreatePartitions
    | AnalyzeTable
    | SetComment
    | EnableRls
    | ForceRls
    | DisableRls
    | CreatePolicy
    | DropPolicy
    | CreateRole
    | GrantRole
    | RevokeRole
    | GrantSchema
    | RevokeSchema
    | GrantTable
    | RevokeTable
    | GrantSchemaSequences
    | RevokeSchemaSequences
    | AlterDefaultPrivileges
    | CreateExtension
    | CreateCollation
    | DropCollation
    | CreateAppendOnlyTrigger
    | DropAppendOnlyTrigger
    | SyncTypeTable
    | RunPython
)
```
<!-- /dorm:sig -->

Type alias.

### `MigrationPlan` {#MigrationPlan}

<!-- dorm:sig pgdorm.typing:MigrationPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    title: str
    schema: str = "public"
    slug: str = ""
    checksum: UUID = field(default_factory=lambda: UUID(int=0))
    ops: tuple[PlanOp, ...] = ()
    steps: tuple[MigrationStep, ...] = ()
    hazards: tuple[MigrationHazard, ...] = ()
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None
    target_snapshot: SchemaSnapshot | None = None
    schemas: tuple[str, ...] = field(default=())
```
<!-- /dorm:sig -->

MigrationPlan(*, version: str, name: str, ops: tuple[pgdorm.migrate._plan._ops.MigrationOp, ...], steps: tuple[pgdorm.migrate._catalog._models.MigrationStep, ...], hazards: tuple[pgdorm.migrate._catalog._models.MigrationHazard, ...], checksum: str, target_snapshot: pgdorm.migrate._catalog._models.SchemaSnapshot | None = None)

### `RenameColumn` {#RenameColumn}

<!-- dorm:sig pgdorm.migrate:RenameColumn -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameColumn:
    def __init__(
        self,
        *,
        table: TableRef,
        old_name: ColRef,
        new_name: str,
        schema: str | None = None,
    ) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameTable:
    def __init__(self, *, old_name: TableRef, new_name: str, schema: str | None = None) -> None: ...
    op_kind: ClassVar[str] = "rename_table"
    old_name: str
    new_name: str
    schema: str | None = None
```
<!-- /dorm:sig -->

RenameTable(*, old_name: str, new_name: str)

### `RunPython` {#RunPython}

<!-- dorm:sig pgdorm.migrate:RunPython -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RunPython:
    def __init__(
        self,
        *,
        name: str,
        fn: Callable[..., Awaitable[None]],
        target_table: TableRef | None = None,
        atomic: bool = True,
    ) -> None: ...
    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[..., Awaitable[None]]
    target_table: str | None = None
    atomic: bool = True
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

RunPython(*, name: str, fn: collections.abc.Callable[[pgdorm.runtime._executors.Transaction], collections.abc.Awaitable[None]], target_table: str | None = None)

### `SetColumnDefault` {#SetColumnDefault}

<!-- dorm:sig pgdorm.migrate:SetColumnDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetColumnDefault:
    def __init__(self, *, table: TableRef, column: ColRef, default_sql: str) -> None: ...
    op_kind: ClassVar[str] = "set_column_default"
    table: str
    column: str
    default_sql: str
```
<!-- /dorm:sig -->

SetColumnDefault(*, table: str, column: str, default_sql: str)

### `SetComment` {#SetComment}

<!-- dorm:sig pgdorm.migrate:SetComment -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetComment:
    def __init__(
        self,
        *,
        table: TableRef,
        comment: str | None,
        column: ColRef | None = None,
        schema: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "set_comment"
    table: str
    comment: str | None
    column: str | None = None
    schema: str | None = None
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md)
<!-- /dorm:sig -->

Set or clear a PostgreSQL `COMMENT ON TABLE` (`column=None`) or `COMMENT ON COLUMN` (`column=...`) description. Pass `comment="description"` to set a comment or `comment=None` to clear it (`IS NULL`); empty strings (`""`) and NUL bytes are rejected at construction time. Emitted automatically by `diff_snapshots()` whenever `Table`/`TypeTable` or column `comment=` metadata changes.

### `SetNotNull` {#SetNotNull}

<!-- dorm:sig pgdorm.migrate:SetNotNull -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetNotNull:
    def __init__(
        self, *, table: TableRef, column: ColRef, constraint_name: str | None = None
    ) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SyncTypeTable:
    def __init__(
        self,
        *,
        table: TableRef,
        pk_column: ColRef,
        pk_pg_type: str,
        seeds: Sequence[tuple[object, object]] = (),
        schema: str | None = None,
        prune: bool = False,
    ) -> None: ...
    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...] = ()
    schema: str | None = None
    prune: bool = False
```
<!-- /dorm:sig -->

SyncTypeTable(*, table: str, pk_column: str, pk_pg_type: str, seeds: tuple[tuple[str, str], ...])

### `ValidateConstraint` {#ValidateConstraint}

<!-- dorm:sig pgdorm.migrate:ValidateConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class ValidateConstraint:
    def __init__(self, *, table: TableRef, name: str) -> None: ...
    op_kind: ClassVar[str] = "validate_constraint"
    table: str
    name: str
```
<!-- /dorm:sig -->

ValidateConstraint(*, table: str, name: str)

---

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migrations: Snapshots & Diff](migrations-snapshots-and-diff.md) | [CLI Reference →](cli.md) |
<!-- /dorm:nav -->

## Rename Operations

### `ReindexIndex` {#ReindexIndex}

<!-- dorm:sig pgdorm.migrate:ReindexIndex -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReindexIndex:
    op_kind: ClassVar[str] = "reindex_index"
    name: str
    schema: str | None = None
    concurrently: bool = True
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

Rebuilds an existing index online via `REINDEX INDEX CONCURRENTLY` (non-transactional maintenance op). See [Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md).

### `RepackTable` {#RepackTable}

<!-- dorm:sig pgdorm.migrate:RepackTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RepackTable:
    def __init__(
        self,
        *,
        table: TableRef,
        concurrently: bool = True,
        analyze: bool = False,
        using_index: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "repack_table"
    table: str
    concurrently: bool = True
    analyze: bool = False
    using_index: str | None = None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

Reclaims table bloat online via `REPACK (CONCURRENTLY)` (non-transactional maintenance op, capability-gated before hitting the wire on older servers). See [Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md).

### `RenameConstraint` {#RenameConstraint}

<!-- dorm:sig pgdorm.migrate:RenameConstraint -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameConstraint:
    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None: ...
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
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RenameIndex:
    def __init__(self, *, table: TableRef, old_name: str, new_name: str) -> None: ...
    op_kind: ClassVar[str] = "rename_index"
    table: str
    old_name: str
    new_name: str
```
<!-- /dorm:sig -->

Migration operation renaming an existing index (`ALTER INDEX ... RENAME TO`).

## Programmable Object & Sequence Operations

---

## Declarative RBAC & Privilege Operations

See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `CreateRole` {#CreateRole}

<!-- dorm:sig pgdorm.migrate:CreateRole -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateRole:
    def __init__(self, *, name: RoleRef) -> None: ...
    op_kind: ClassVar[str] = "create_role"
    name: str
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Create a cluster-global `NOLOGIN NOBYPASSRLS` capability role.

### `GrantRole` {#GrantRole}

<!-- dorm:sig pgdorm.migrate:GrantRole -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantRole:
    def __init__(self, *, role: RoleRef, grantee: RoleRef) -> None: ...
    op_kind: ClassVar[str] = "grant_role"
    role: str
    grantee: str
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Grant membership in a capability role to a grantee role.

### `RevokeRole` {#RevokeRole}

<!-- dorm:sig pgdorm.migrate:RevokeRole -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeRole:
    def __init__(self, *, role: RoleRef, grantee: RoleRef) -> None: ...
    op_kind: ClassVar[str] = "revoke_role"
    role: str
    grantee: str
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Revoke membership in a capability role from a grantee role.

### `GrantSchema` {#GrantSchema}

<!-- dorm:sig pgdorm.migrate:GrantSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchema:
    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None: ...
    op_kind: ClassVar[str] = "grant_schema"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Grant schema-level privileges (`USAGE`, `CREATE`) to a role.

### `RevokeSchema` {#RevokeSchema}

<!-- dorm:sig pgdorm.migrate:RevokeSchema -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchema:
    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None: ...
    op_kind: ClassVar[str] = "revoke_schema"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Revoke schema-level privileges (`USAGE`, `CREATE`) from a role.

### `GrantTable` {#GrantTable}

<!-- dorm:sig pgdorm.migrate:GrantTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantTable:
    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivilegeInput,
        schema: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "grant_table"
    table: str
    role: str
    privileges: tuple[Privilege, ...]
    schema: str | None = None
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Grant DML/DDL privileges on a table to a role.

### `RevokeTable` {#RevokeTable}

<!-- dorm:sig pgdorm.migrate:RevokeTable -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeTable:
    def __init__(
        self,
        *,
        table: TableRef,
        role: RoleRef,
        privileges: PrivilegeInput,
        schema: str | None = None,
    ) -> None: ...
    op_kind: ClassVar[str] = "revoke_table"
    table: str
    role: str
    privileges: tuple[Privilege, ...]
    schema: str | None = None
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Revoke DML/DDL privileges on a table from a role.

### `GrantSchemaSequences` {#GrantSchemaSequences}

<!-- dorm:sig pgdorm.migrate:GrantSchemaSequences -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class GrantSchemaSequences:
    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None: ...
    op_kind: ClassVar[str] = "grant_schema_sequences"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Grant privileges on all sequences in a schema to a role.

### `RevokeSchemaSequences` {#RevokeSchemaSequences}

<!-- dorm:sig pgdorm.migrate:RevokeSchemaSequences -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RevokeSchemaSequences:
    def __init__(self, *, schema: str, role: RoleRef, privileges: PrivilegeInput) -> None: ...
    op_kind: ClassVar[str] = "revoke_schema_sequences"
    schema: str
    role: str
    privileges: tuple[Privilege, ...]
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Revoke privileges on all sequences in a schema from a role.

### `AlterDefaultPrivileges` {#AlterDefaultPrivileges}

<!-- dorm:sig pgdorm.migrate:AlterDefaultPrivileges -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AlterDefaultPrivileges:
    def __init__(
        self,
        *,
        schema: str,
        role: RoleRef,
        object_kind: DefaultPrivilegeObject | str,
        privileges: PrivilegeInput,
        revoke: bool = False,
    ) -> None: ...
    op_kind: ClassVar[str] = "alter_default_privileges"
    schema: str
    role: str
    object_kind: DefaultPrivilegeObject
    privileges: tuple[Privilege, ...]
    revoke: bool = False
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Configure `ALTER DEFAULT PRIVILEGES` for future tables or sequences in a schema.


