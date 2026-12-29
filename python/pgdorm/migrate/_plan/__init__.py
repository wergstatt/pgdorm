"""`pgdorm.migrate._plan` facade: ops, diff, ordering, compilation, render, replay, and rebase."""

from pgdorm.migrate._plan._alembic import (
    AlembicRevision,
    parse_alembic_versions_dir,
    resolve_alembic_lineage,
)
from pgdorm.migrate._plan._compile import compile_plan
from pgdorm.migrate._plan._diff import (
    apply_rename_overrides,
    detect_drift,
    detect_potential_renames,
    diff_snapshots,
    format_rename_hints,
)
from pgdorm.migrate._plan._historical import SnapshotTables, historical_table
from pgdorm.migrate._plan._op_base import (
    ColumnDdlSpec,
    OperationDependency,
    PartitionSpec,
    PlanOp,
    col_spec,
    index_ddl_spec,
    normalize_migration_ops,
)
from pgdorm.migrate._plan._ops_col_alter import (
    AlterColumnExpression,
    AlterColumnType,
    DropColumnDefault,
    DropNotNull,
    SetColumnDefault,
    SetNotNull,
)
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_con_check import AddCheck, AddExclude, AddTemporalConstraint
from pgdorm.migrate._plan._ops_con_coerce import (
    _format_create_index_sql as format_create_index_sql,
)
from pgdorm.migrate._plan._ops_constraints import AddForeignKey, AddPrimaryKey, AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintEnforced,
    DropConstraint,
    RenameConstraint,
    ValidateConstraint,
)
from pgdorm.migrate._plan._ops_data import RunPython, SyncTypeTable
from pgdorm.migrate._plan._ops_ext_coll import (
    CreateAppendOnlyTrigger,
    CreateCollation,
    CreateExtension,
    DropAppendOnlyTrigger,
    DropCollation,
)
from pgdorm.migrate._plan._ops_index import CreateIndex, DropIndex, RenameIndex
from pgdorm.migrate._plan._ops_maint import (
    AnalyzeTable,
    CreatePartitions,
    ReindexIndex,
    RepackTable,
    SetComment,
)
from pgdorm.migrate._plan._ops_policy import (
    CreatePolicy,
    DisableRls,
    DropPolicy,
    EnableRls,
    ForceRls,
)
from pgdorm.migrate._plan._ops_rbac import (
    CreateRole,
    GrantRole,
    GrantSchema,
    RevokeRole,
    RevokeSchema,
)
from pgdorm.migrate._plan._ops_rbac_grants import (
    AlterDefaultPrivileges,
    GrantSchemaSequences,
    GrantTable,
    RevokeSchemaSequences,
    RevokeTable,
)
from pgdorm.migrate._plan._ops_table import (
    AlterTableStorageParams,
    CreateSchema,
    CreateTable,
    DropSchema,
    DropTable,
    RenameTable,
)
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate._plan._rebase import (
    RebasedMigration,
    RebaseResult,
    SquashModelContext,
    SquashResult,
    rebase_migration_files,
    squash_migration_files,
)
from pgdorm.migrate._plan._render import render_python_migration
from pgdorm.migrate._plan._replay import replay_migrations_to_snapshot
from pgdorm.migrate._plan._versioning import (
    DiscoveredMigrationFile,
    Migration,
    compute_checksum,
    discover_migration_files,
    discover_migrations,
    format_migration_slug,
    format_migration_version,
    new_migration_version,
    next_migration_version_after,
    op_to_dict,
    parse_migration_version,
    verify_migration_chain,
)

type MigrationOp = (
    CreateSchema
    | DropSchema
    | CreateTable
    | DropTable
    | RenameTable
    | AlterTableStorageParams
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

__all__ = [
    "AddCheck",
    "AddColumn",
    "AddExclude",
    "AddForeignKey",
    "AddPrimaryKey",
    "AddTemporalConstraint",
    "AddUnique",
    "AlembicRevision",
    "AlterColumnExpression",
    "AlterColumnType",
    "AlterConstraintEnforced",
    "AlterDefaultPrivileges",
    "AlterTableStorageParams",
    "AnalyzeTable",
    "ColumnDdlSpec",
    "CreateAppendOnlyTrigger",
    "CreateCollation",
    "CreateExtension",
    "CreateIndex",
    "CreatePartitions",
    "CreatePolicy",
    "CreateRole",
    "CreateSchema",
    "CreateTable",
    "DisableRls",
    "DiscoveredMigrationFile",
    "DropAppendOnlyTrigger",
    "DropCollation",
    "DropColumn",
    "DropColumnDefault",
    "DropConstraint",
    "DropIndex",
    "DropNotNull",
    "DropPolicy",
    "DropSchema",
    "DropTable",
    "EnableRls",
    "ForceRls",
    "GrantRole",
    "GrantSchema",
    "GrantSchemaSequences",
    "GrantTable",
    "Migration",
    "MigrationOp",
    "OperationDependency",
    "PartitionSpec",
    "PlanOp",
    "RebaseResult",
    "RebasedMigration",
    "ReindexIndex",
    "RenameColumn",
    "RenameConstraint",
    "RenameIndex",
    "RenameTable",
    "RepackTable",
    "RevokeRole",
    "RevokeSchema",
    "RevokeSchemaSequences",
    "RevokeTable",
    "RunPython",
    "SetColumnDefault",
    "SetComment",
    "SetNotNull",
    "SnapshotTables",
    "SquashModelContext",
    "SquashResult",
    "SyncTypeTable",
    "ValidateConstraint",
    "apply_rename_overrides",
    "col_spec",
    "compile_plan",
    "compute_checksum",
    "detect_drift",
    "detect_potential_renames",
    "diff_snapshots",
    "discover_migration_files",
    "discover_migrations",
    "format_create_index_sql",
    "format_migration_slug",
    "format_migration_version",
    "format_rename_hints",
    "historical_table",
    "index_ddl_spec",
    "new_migration_version",
    "next_migration_version_after",
    "normalize_migration_ops",
    "op_to_dict",
    "order_ops_by_dependencies",
    "parse_alembic_versions_dir",
    "parse_migration_version",
    "rebase_migration_files",
    "render_python_migration",
    "replay_migrations_to_snapshot",
    "resolve_alembic_lineage",
    "squash_migration_files",
    "verify_migration_chain",
]
