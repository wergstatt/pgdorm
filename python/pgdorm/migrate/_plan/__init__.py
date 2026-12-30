"""`pgdorm.migrate._plan` facade: ops, diff, ordering, compilation, render, replay, and rebase."""

from pgdorm.migrate._plan._compile import compile_migration as compile_migration
from pgdorm.migrate._plan._compile import compile_plan as compile_plan
from pgdorm.migrate._plan._diff import detect_drift as detect_drift
from pgdorm.migrate._plan._diff import detect_potential_renames as detect_potential_renames
from pgdorm.migrate._plan._diff import diff_snapshots as diff_snapshots
from pgdorm.migrate._plan._diff_rbac import (
    full_role_revocation_hazards as full_role_revocation_hazards,
)
from pgdorm.migrate._plan._historical import SnapshotTables as SnapshotTables
from pgdorm.migrate._plan._historical import historical_table as historical_table
from pgdorm.migrate._plan._op_base import OperationDependency as OperationDependency
from pgdorm.migrate._plan._op_base import PartitionSpec as PartitionSpec
from pgdorm.migrate._plan._op_base import PlanOp as PlanOp
from pgdorm.migrate._plan._op_base import index_ddl_spec as index_ddl_spec
from pgdorm.migrate._plan._op_base import normalize_migration_ops as normalize_migration_ops
from pgdorm.migrate._plan._ops_col_alter import AlterColumnExpression as AlterColumnExpression
from pgdorm.migrate._plan._ops_col_alter import AlterColumnType as AlterColumnType
from pgdorm.migrate._plan._ops_col_alter import DropColumnDefault as DropColumnDefault
from pgdorm.migrate._plan._ops_col_alter import DropIdentity as DropIdentity
from pgdorm.migrate._plan._ops_col_alter import DropNotNull as DropNotNull
from pgdorm.migrate._plan._ops_col_alter import SetColumnDefault as SetColumnDefault
from pgdorm.migrate._plan._ops_col_alter import SetNotNull as SetNotNull
from pgdorm.migrate._plan._ops_columns import AddColumn as AddColumn
from pgdorm.migrate._plan._ops_columns import DropColumn as DropColumn
from pgdorm.migrate._plan._ops_columns import RenameColumn as RenameColumn
from pgdorm.migrate._plan._ops_con_check import AddCheck as AddCheck
from pgdorm.migrate._plan._ops_con_check import AddExclude as AddExclude
from pgdorm.migrate._plan._ops_con_check import AddTemporalConstraint as AddTemporalConstraint
from pgdorm.migrate._plan._ops_con_coerce import (
    format_create_index_sql as format_create_index_sql,
)
from pgdorm.migrate._plan._ops_constraints import AddForeignKey as AddForeignKey
from pgdorm.migrate._plan._ops_constraints import AddPrimaryKey as AddPrimaryKey
from pgdorm.migrate._plan._ops_constraints import AddUnique as AddUnique
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintDeferrable as AlterConstraintDeferrable,
)
from pgdorm.migrate._plan._ops_constraints_misc import (
    AlterConstraintEnforced as AlterConstraintEnforced,
)
from pgdorm.migrate._plan._ops_constraints_misc import DropConstraint as DropConstraint
from pgdorm.migrate._plan._ops_constraints_misc import RenameConstraint as RenameConstraint
from pgdorm.migrate._plan._ops_constraints_misc import ValidateConstraint as ValidateConstraint
from pgdorm.migrate._plan._ops_data import RunPython as RunPython
from pgdorm.migrate._plan._ops_data import SyncTypeTable as SyncTypeTable
from pgdorm.migrate._plan._ops_ext_coll import CreateCollation as CreateCollation
from pgdorm.migrate._plan._ops_ext_coll import CreateExtension as CreateExtension
from pgdorm.migrate._plan._ops_ext_coll import DropCollation as DropCollation
from pgdorm.migrate._plan._ops_index import CreateIndex as CreateIndex
from pgdorm.migrate._plan._ops_index import DropIndex as DropIndex
from pgdorm.migrate._plan._ops_index import RenameIndex as RenameIndex
from pgdorm.migrate._plan._ops_maint import AnalyzeTable as AnalyzeTable
from pgdorm.migrate._plan._ops_maint import AttachPartition as AttachPartition
from pgdorm.migrate._plan._ops_maint import CreatePartitions as CreatePartitions
from pgdorm.migrate._plan._ops_maint import ReindexIndex as ReindexIndex
from pgdorm.migrate._plan._ops_maint import RepackTable as RepackTable
from pgdorm.migrate._plan._ops_maint import SetComment as SetComment
from pgdorm.migrate._plan._ops_maint import SyncIdentitySequence as SyncIdentitySequence
from pgdorm.migrate._plan._ops_policy import CreatePolicy as CreatePolicy
from pgdorm.migrate._plan._ops_policy import DisableRls as DisableRls
from pgdorm.migrate._plan._ops_policy import DropPolicy as DropPolicy
from pgdorm.migrate._plan._ops_policy import EnableRls as EnableRls
from pgdorm.migrate._plan._ops_policy import ForceRls as ForceRls
from pgdorm.migrate._plan._ops_rbac import AlterDefaultPrivileges as AlterDefaultPrivileges
from pgdorm.migrate._plan._ops_rbac import CreateRole as CreateRole
from pgdorm.migrate._plan._ops_rbac import GrantRole as GrantRole
from pgdorm.migrate._plan._ops_rbac import GrantSchema as GrantSchema
from pgdorm.migrate._plan._ops_rbac import RevokeRole as RevokeRole
from pgdorm.migrate._plan._ops_rbac import RevokeSchema as RevokeSchema
from pgdorm.migrate._plan._ops_rbac import UnmanageRole as UnmanageRole
from pgdorm.migrate._plan._ops_rbac_grants import GrantSchemaSequences as GrantSchemaSequences
from pgdorm.migrate._plan._ops_rbac_grants import GrantTable as GrantTable
from pgdorm.migrate._plan._ops_rbac_grants import RevokeSchemaSequences as RevokeSchemaSequences
from pgdorm.migrate._plan._ops_rbac_grants import RevokeTable as RevokeTable
from pgdorm.migrate._plan._ops_table import AlterTableStorageParams as AlterTableStorageParams
from pgdorm.migrate._plan._ops_table import CreateSchema as CreateSchema
from pgdorm.migrate._plan._ops_table import CreateTable as CreateTable
from pgdorm.migrate._plan._ops_table import DropSchema as DropSchema
from pgdorm.migrate._plan._ops_table import DropTable as DropTable
from pgdorm.migrate._plan._ops_table import RenameTable as RenameTable
from pgdorm.migrate._plan._ops_triggers import SetAppendOnly as SetAppendOnly
from pgdorm.migrate._plan._order import order_ops_by_dependencies as order_ops_by_dependencies
from pgdorm.migrate._plan._partition_cutover import (
    plan_range_partition_cutover as plan_range_partition_cutover,
)
from pgdorm.migrate._plan._rebase import RebasedMigration as RebasedMigration
from pgdorm.migrate._plan._rebase import RebaseResult as RebaseResult
from pgdorm.migrate._plan._rebase import SquashModelContext as SquashModelContext
from pgdorm.migrate._plan._rebase import SquashResult as SquashResult
from pgdorm.migrate._plan._rebase import rebase_migration_files as rebase_migration_files
from pgdorm.migrate._plan._rebase import squash_migration_files as squash_migration_files
from pgdorm.migrate._plan._renames import apply_rename_overrides as apply_rename_overrides
from pgdorm.migrate._plan._renames import (
    diff_snapshots_with_renames as diff_snapshots_with_renames,
)
from pgdorm.migrate._plan._renames import format_rename_hints as format_rename_hints
from pgdorm.migrate._plan._renames import verify_ops_reach_target as verify_ops_reach_target
from pgdorm.migrate._plan._render import render_python_migration as render_python_migration
from pgdorm.migrate._plan._replay import (
    replay_migrations_to_snapshot as replay_migrations_to_snapshot,
)
from pgdorm.migrate._plan._versioning import DiscoveredMigrationFile as DiscoveredMigrationFile
from pgdorm.migrate._plan._versioning import Migration as Migration
from pgdorm.migrate._plan._versioning import compute_checksum as compute_checksum
from pgdorm.migrate._plan._versioning import discover_migration_files as discover_migration_files
from pgdorm.migrate._plan._versioning import discover_migrations as discover_migrations
from pgdorm.migrate._plan._versioning import format_migration_slug as format_migration_slug
from pgdorm.migrate._plan._versioning import format_migration_version as format_migration_version
from pgdorm.migrate._plan._versioning import new_migration_version as new_migration_version
from pgdorm.migrate._plan._versioning import (
    next_migration_version_after as next_migration_version_after,
)
from pgdorm.migrate._plan._versioning import op_to_dict as op_to_dict
from pgdorm.migrate._plan._versioning import parse_migration_version as parse_migration_version
from pgdorm.migrate._plan._versioning import verify_migration_chain as verify_migration_chain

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
    | DropIdentity
    | AddPrimaryKey
    | AddForeignKey
    | AddUnique
    | AddCheck
    | AddExclude
    | AddTemporalConstraint
    | DropConstraint
    | RenameConstraint
    | ValidateConstraint
    | AlterConstraintDeferrable
    | AlterConstraintEnforced
    | CreateIndex
    | DropIndex
    | RenameIndex
    | ReindexIndex
    | RepackTable
    | CreatePartitions
    | AttachPartition
    | SyncIdentitySequence
    | AnalyzeTable
    | SetComment
    | EnableRls
    | ForceRls
    | DisableRls
    | CreatePolicy
    | DropPolicy
    | CreateRole
    | UnmanageRole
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
    | SetAppendOnly
    | SyncTypeTable
    | RunPython
)
