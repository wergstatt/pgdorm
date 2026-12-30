# Migrations: Operations & Escape Hatches

All typed `MigrationOp` dataclasses, helper constructors, and brownfield `legacy_*` SQL expression escape hatches. See [Renovations Ch. 2 — Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md) and [Porting Existing Apps](../guide/porting-existing-apps.md).

---

## Migration Operations (`MigrationOp`)

### `AddCheck` {#AddCheck}

<!-- dorm:sig pgdorm.migrate:AddCheck -->
<!-- /dorm:sig -->

AddCheck(*, table: str, check: pgdorm.migrate._catalog._models.CheckSnapshot)

### `AddColumn` {#AddColumn}

<!-- dorm:sig pgdorm.migrate:AddColumn -->
<!-- /dorm:sig -->

AddColumn(*, table: str, column: pgdorm.migrate._catalog._models.ColumnSnapshot)

### `AddExclude` {#AddExclude}

<!-- dorm:sig pgdorm.migrate:AddExclude -->
<!-- /dorm:sig -->

Adds a PostgreSQL `EXCLUDE USING <method> (...)` constraint described by an `ExcludeSnapshot` to an existing table.

### `AddForeignKey` {#AddForeignKey}

<!-- dorm:sig pgdorm.migrate:AddForeignKey -->
<!-- /dorm:sig -->

AddForeignKey(*, table: str, fk: pgdorm.migrate._catalog._models.FkSnapshot)

### `AddPrimaryKey` {#AddPrimaryKey}

<!-- dorm:sig pgdorm.migrate:AddPrimaryKey -->
<!-- /dorm:sig -->

AddPrimaryKey(*, table: str, name: str, columns: tuple[str, ...])

### `AddTemporalConstraint` {#AddTemporalConstraint}

<!-- dorm:sig pgdorm.migrate:AddTemporalConstraint -->
<!-- /dorm:sig -->

AddTemporalConstraint(*, table: str, temporal: pgdorm.migrate._catalog._models.TemporalSnapshot)

### `AddUnique` {#AddUnique}

<!-- dorm:sig pgdorm.migrate:AddUnique -->
<!-- /dorm:sig -->

AddUnique(*, table: str, unique: pgdorm.migrate._catalog._models.UniqueSnapshot, transactional_only: bool = False)

### `AlterColumnExpression` {#AlterColumnExpression}

<!-- dorm:sig pgdorm.migrate:AlterColumnExpression -->
<!-- /dorm:sig -->

AlterColumnExpression(*, table: str, column: str, old_expr: str | None = None, new_expr: str, stored: bool = False)

### `AlterColumnType` {#AlterColumnType}

<!-- dorm:sig pgdorm.migrate:AlterColumnType -->
<!-- /dorm:sig -->

AlterColumnType(*, table: str, column: str, old_type: str | None = None, new_type: str, using_sql: str | None = None)

### `AlterConstraintEnforced` {#AlterConstraintEnforced}

<!-- dorm:sig pgdorm.migrate:AlterConstraintEnforced -->
<!-- /dorm:sig -->

AlterConstraintEnforced(*, table: str, name: str, enforced: bool)

### `AlterConstraintDeferrable` {#AlterConstraintDeferrable}

<!-- dorm:sig pgdorm.migrate:AlterConstraintDeferrable -->
<!-- /dorm:sig -->

Toggle a constraint's `DEFERRABLE` / `INITIALLY DEFERRED` attributes (`ALTER TABLE ... ALTER CONSTRAINT ...`).

### `AttachPartition` {#AttachPartition}

<!-- dorm:sig pgdorm.migrate:AttachPartition -->
<!-- /dorm:sig -->

Attach an existing standalone table as a partition of a partitioned parent table (`ALTER TABLE ... ATTACH PARTITION ...`). Used by zero-copy range partitioning cutovers (`plan_range_partition_cutover`).

### `DropIdentity` {#DropIdentity}

<!-- dorm:sig pgdorm.migrate:DropIdentity -->
<!-- /dorm:sig -->

Remove `GENERATED ... AS IDENTITY` from a column (`ALTER TABLE ... ALTER COLUMN ... DROP IDENTITY [IF EXISTS]`).

### `SyncIdentitySequence` {#SyncIdentitySequence}

<!-- dorm:sig pgdorm.migrate:SyncIdentitySequence -->
<!-- /dorm:sig -->

Advance a table's identity sequence past `MAX(<column>)` from a source table (used during zero-copy range partitioning cutovers so newly inserted IDs never collide with legacy rows).

### `AlterTableStorageParams` {#AlterTableStorageParams}

<!-- dorm:sig pgdorm.migrate:AlterTableStorageParams -->
<!-- /dorm:sig -->

Alter table-level PostgreSQL storage parameters (`ALTER TABLE ... SET (...)` / `RESET (...)`, e.g. `fillfactor` or `autovacuum_*`).

### `AnalyzeTable` {#AnalyzeTable}

<!-- dorm:sig pgdorm.migrate:AnalyzeTable -->
<!-- /dorm:sig -->

AnalyzeTable(*, table: str)

### `CreateIndex` {#CreateIndex}

<!-- dorm:sig pgdorm.migrate:CreateIndex -->
<!-- /dorm:sig -->

CreateIndex(*, table: str, index: pgdorm.migrate._catalog._models.IndexSnapshot, partitioned: bool = False)

### `CreatePolicy` {#CreatePolicy}

<!-- dorm:sig pgdorm.migrate:CreatePolicy -->
<!-- /dorm:sig -->

CreatePolicy(*, table: str, name: str, using_sql: str, with_check_sql: str | None = None)

### `CreateCollation` {#CreateCollation}

<!-- dorm:sig pgdorm.migrate:CreateCollation -->
<!-- /dorm:sig -->

Creates a PostgreSQL collation (such as a deterministic or natural-sort ICU collation). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `PartitionSpec` {#PartitionSpec}

<!-- dorm:sig pgdorm.migrate:PartitionSpec -->
<!-- /dorm:sig -->

Serializable child-partition specification (`name`, `for_values`, `is_default`, plus `PartitionSpec.from_bounds(...)`) passed to `CreatePartitions`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `CreatePartitions` {#CreatePartitions}

<!-- dorm:sig pgdorm.migrate:CreatePartitions -->
<!-- /dorm:sig -->

Declarative migration operation creating one or more child partitions (`CREATE TABLE [IF NOT EXISTS] <name> PARTITION OF <parent> ...`) on a partitioned table. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `CreateExtension` {#CreateExtension}

<!-- dorm:sig pgdorm.migrate:CreateExtension -->
<!-- /dorm:sig -->

Installs a database-wide extension the schema needs, with `CREATE EXTENSION IF NOT EXISTS ... WITH SCHEMA "public"`. You rarely write it yourself: `snapshot_from_tables()` records the extensions your models need (today `btree_gist`, for `WITHOUT OVERLAPS` keys that include a scalar column), and `diff_snapshots()` plans this op ahead of the tables that depend on it. `pool.create_all()` installs the same extensions. pgdorm never drops an extension, because other schemas in the database may rely on it; `check_drift()` reports a required extension that has gone missing.

### `CreateSchema` {#CreateSchema}

<!-- dorm:sig pgdorm.migrate:CreateSchema -->
<!-- /dorm:sig -->

CreateSchema(*, schema: str, if_not_exists: bool = True)

### `CreateTable` {#CreateTable}

<!-- dorm:sig pgdorm.migrate:CreateTable -->
<!-- /dorm:sig -->

CreateTable(*, table: pgdorm.migrate._catalog._models.TableSnapshot, defer_fks: tuple[str, ...] = ())

### `DisableRls` {#DisableRls}

<!-- dorm:sig pgdorm.migrate:DisableRls -->
<!-- /dorm:sig -->

Disable row-level security (`ALTER TABLE ... NO FORCE ROW LEVEL SECURITY` / `DISABLE ROW LEVEL SECURITY`); emitted automatically when reversing `EnableRls` (`HazardLevel.BREAKING`).

### `DropCollation` {#DropCollation}

<!-- dorm:sig pgdorm.migrate:DropCollation -->
<!-- /dorm:sig -->

Drops a PostgreSQL collation (supports `if_exists=True` and `cascade=True`). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `DropColumn` {#DropColumn}

<!-- dorm:sig pgdorm.migrate:DropColumn -->
<!-- /dorm:sig -->

DropColumn(*, table: str, column: str)

### `DropColumnDefault` {#DropColumnDefault}

<!-- dorm:sig pgdorm.migrate:DropColumnDefault -->
<!-- /dorm:sig -->

DropColumnDefault(*, table: str, column: str)

### `DropConstraint` {#DropConstraint}

<!-- dorm:sig pgdorm.migrate:DropConstraint -->
<!-- /dorm:sig -->

DropConstraint(*, table: str, name: str, constraint_kind: Literal['fk', 'pk', 'unique', 'check', 'temporal', 'unknown'] = 'unknown')

### `DropIndex` {#DropIndex}

<!-- dorm:sig pgdorm.migrate:DropIndex -->
<!-- /dorm:sig -->

DropIndex(*, table: str, name: str, partitioned: bool = False)

### `DropNotNull` {#DropNotNull}

<!-- dorm:sig pgdorm.migrate:DropNotNull -->
<!-- /dorm:sig -->

DropNotNull(*, table: str, column: str)

### `DropPolicy` {#DropPolicy}

<!-- dorm:sig pgdorm.migrate:DropPolicy -->
<!-- /dorm:sig -->

Drop a PostgreSQL RLS policy (`DROP POLICY [IF EXISTS] <name> ON <table>`); emitted automatically when reversing `CreatePolicy` (`HazardLevel.BREAKING`, itself irreversible).

### `DropSchema` {#DropSchema}

<!-- dorm:sig pgdorm.migrate:DropSchema -->
<!-- /dorm:sig -->

DropSchema(*, schema: str, if_exists: bool = True, cascade: bool = False)

### `DropTable` {#DropTable}

<!-- dorm:sig pgdorm.migrate:DropTable -->
<!-- /dorm:sig -->

DropTable(*, table: str, cascade: bool = False)

### `EnableRls` {#EnableRls}

<!-- dorm:sig pgdorm.migrate:EnableRls -->
<!-- /dorm:sig -->

EnableRls(*, table: TableRef, force: bool = True)

### `ForceRls` {#ForceRls}

<!-- dorm:sig pgdorm.migrate:ForceRls -->
<!-- /dorm:sig -->

Toggles `FORCE ROW LEVEL SECURITY` / `NO FORCE ROW LEVEL SECURITY` on a table (accepts a typed `pgd.Table` / `pgd.TypeTable` class or table name string). See [Multi-Tenancy & RLS](../story/14_multitenancy_rls.md).

### `Migration` {#Migration}

<!-- dorm:sig pgdorm.migrate:Migration -->
<!-- /dorm:sig -->

Pure immutable migration value (no subclassing ceremony required). Exposes `.checksum` (deterministic MD5 `UUID` over `(version, ops)`), `.to_dict()` / `.from_dict(..., verify_checksum=True)`, and `.to_json()` / `.from_json(..., verify_checksum=True)` for tamper-sealed structural JSON manifests.

### `MigrationApp` {#MigrationApp}

<!-- dorm:sig pgdorm.migrate:MigrationApp -->
<!-- /dorm:sig -->

Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`. Register versioned `.py` revisions via `migrations=pgdm.discover_migrations(Path("migrations"))` or let `app.resolve_migrations(migrations_dir=...)` fall back cleanly from an explicit directory override to `app.migrations` and then `app.migrations_dir`. `migrations=` accepts only code-defined `pgdm.Migration` values and raises `TypeError` if passed persisted `MigrationRecord` rows (such as those returned by `baseline_schema()` or `sync_schema()`). Pass `ignore_tables=frozenset(...)` to exclude unmanaged tables from `plan`, `sync`, and `drift`.

### `MigrationOp` {#MigrationOp}

<!-- dorm:sig pgdorm.migrate:MigrationOp -->
<!-- /dorm:sig -->

Type alias.

### `MigrationPlan` {#MigrationPlan}

<!-- dorm:sig pgdorm.typing:MigrationPlan -->
<!-- /dorm:sig -->

MigrationPlan(*, version: str, name: str, ops: tuple[pgdorm.migrate._plan._ops.MigrationOp, ...], steps: tuple[pgdorm.migrate._catalog._models.MigrationStep, ...], hazards: tuple[pgdorm.migrate._catalog._models.MigrationHazard, ...], checksum: str, target_snapshot: pgdorm.migrate._catalog._models.SchemaSnapshot | None = None)

### `RenameColumn` {#RenameColumn}

<!-- dorm:sig pgdorm.migrate:RenameColumn -->
<!-- /dorm:sig -->

RenameColumn(*, table: str, old_name: str, new_name: str)

### `RenameTable` {#RenameTable}

<!-- dorm:sig pgdorm.migrate:RenameTable -->
<!-- /dorm:sig -->

RenameTable(*, old_name: str, new_name: str)

### `RunPython` {#RunPython}

<!-- dorm:sig pgdorm.migrate:RunPython -->
<!-- /dorm:sig -->

RunPython(*, name: str, fn: collections.abc.Callable[[pgdorm.runtime._executors.Transaction], collections.abc.Awaitable[None]], target_table: str | None = None)

### `SetAppendOnly` {#SetAppendOnly}

<!-- dorm:sig pgdorm.migrate:SetAppendOnly -->
<!-- /dorm:sig -->

Model-driven declarative migration operation enabling (`enabled=True`) or disabling (`enabled=False`, `HazardLevel.BREAKING`) canonical append-only immutability triggers (`BEFORE UPDATE OR DELETE ... FOR EACH ROW` and `BEFORE TRUNCATE ... FOR EACH STATEMENT` calling `_pgdorm_forbid_mutation()`). Emitted automatically when toggling `append_only=True` on a `pgd.Table` or repairing missing/disabled/tampered triggers. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `SetColumnDefault` {#SetColumnDefault}

<!-- dorm:sig pgdorm.migrate:SetColumnDefault -->
<!-- /dorm:sig -->

SetColumnDefault(*, table: str, column: str, default_sql: str)

### `SetComment` {#SetComment}

<!-- dorm:sig pgdorm.migrate:SetComment -->
<!-- /dorm:sig -->

Set or clear a PostgreSQL `COMMENT ON TABLE` (`column=None`) or `COMMENT ON COLUMN` (`column=...`) description. Pass `comment="description"` to set a comment or `comment=None` to clear it (`IS NULL`); empty strings (`""`) and NUL bytes are rejected at construction time. Emitted automatically by `diff_snapshots()` whenever `Table`/`TypeTable` or column `comment=` metadata changes.

### `SetNotNull` {#SetNotNull}

<!-- dorm:sig pgdorm.migrate:SetNotNull -->
<!-- /dorm:sig -->

SetNotNull(*, table: str, column: str, constraint_name: str | None = None)

### `SyncTypeTable` {#SyncTypeTable}

<!-- dorm:sig pgdorm.migrate:SyncTypeTable -->
<!-- /dorm:sig -->

SyncTypeTable(*, table: str, pk_column: str, pk_pg_type: str, seeds: tuple[tuple[str, str], ...])

### `ValidateConstraint` {#ValidateConstraint}

<!-- dorm:sig pgdorm.migrate:ValidateConstraint -->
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
<!-- /dorm:sig -->

Rebuilds an existing index online via `REINDEX INDEX CONCURRENTLY` (non-transactional maintenance op). See [Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md).

### `RepackTable` {#RepackTable}

<!-- dorm:sig pgdorm.migrate:RepackTable -->
<!-- /dorm:sig -->

Reclaims table bloat online via `REPACK (CONCURRENTLY)` (non-transactional maintenance op, capability-gated before hitting the wire on older servers). See [Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md).

### `RenameConstraint` {#RenameConstraint}

<!-- dorm:sig pgdorm.migrate:RenameConstraint -->
<!-- /dorm:sig -->

Migration operation renaming an existing table constraint (`ALTER TABLE ... RENAME CONSTRAINT`).

### `RenameIndex` {#RenameIndex}

<!-- dorm:sig pgdorm.migrate:RenameIndex -->
<!-- /dorm:sig -->

Migration operation renaming an existing index (`ALTER INDEX ... RENAME TO`).

## Programmable Object & Sequence Operations

---

## Declarative RBAC & Privilege Operations

See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `CreateRole` {#CreateRole}

<!-- dorm:sig pgdorm.migrate:CreateRole -->
<!-- /dorm:sig -->

Create a cluster-global `NOLOGIN NOBYPASSRLS` capability role.

### `GrantRole` {#GrantRole}

<!-- dorm:sig pgdorm.migrate:GrantRole -->
<!-- /dorm:sig -->

Grant membership in a capability role to a grantee role.

### `RevokeRole` {#RevokeRole}

<!-- dorm:sig pgdorm.migrate:RevokeRole -->
<!-- /dorm:sig -->

Revoke membership in a capability role from a grantee role.

### `UnmanageRole` {#UnmanageRole}

<!-- dorm:sig pgdorm.migrate:UnmanageRole -->
<!-- /dorm:sig -->

Stop managing a previously tracked capability role in `pgdorm` without executing `DROP ROLE` (emitted after revoking its managed privileges and role memberships).

### `GrantSchema` {#GrantSchema}

<!-- dorm:sig pgdorm.migrate:GrantSchema -->
<!-- /dorm:sig -->

Grant schema-level privileges (`USAGE`, `CREATE`) to a role.

### `RevokeSchema` {#RevokeSchema}

<!-- dorm:sig pgdorm.migrate:RevokeSchema -->
<!-- /dorm:sig -->

Revoke schema-level privileges (`USAGE`, `CREATE`) from a role.

### `GrantTable` {#GrantTable}

<!-- dorm:sig pgdorm.migrate:GrantTable -->
<!-- /dorm:sig -->

Grant DML/DDL privileges on a table to a role.

### `RevokeTable` {#RevokeTable}

<!-- dorm:sig pgdorm.migrate:RevokeTable -->
<!-- /dorm:sig -->

Revoke DML/DDL privileges on a table from a role.

### `GrantSchemaSequences` {#GrantSchemaSequences}

<!-- dorm:sig pgdorm.migrate:GrantSchemaSequences -->
<!-- /dorm:sig -->

Grant privileges on all sequences in a schema to a role.

### `RevokeSchemaSequences` {#RevokeSchemaSequences}

<!-- dorm:sig pgdorm.migrate:RevokeSchemaSequences -->
<!-- /dorm:sig -->

Revoke privileges on all sequences in a schema from a role.

### `AlterDefaultPrivileges` {#AlterDefaultPrivileges}

<!-- dorm:sig pgdorm.migrate:AlterDefaultPrivileges -->
<!-- /dorm:sig -->

Configure `ALTER DEFAULT PRIVILEGES` for future tables or sequences in a schema.


