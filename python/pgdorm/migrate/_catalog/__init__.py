"""`pgdorm.migrate._catalog` facade: snapshots, normalization, and live introspection."""

from pgdorm.migrate._catalog._canon import (
    canonicalize_snapshot_with_pg as canonicalize_snapshot_with_pg,
)
from pgdorm.migrate._catalog._canon import (
    canonicalize_snapshot_with_pg_report as canonicalize_snapshot_with_pg_report,
)
from pgdorm.migrate._catalog._errors import ChecksumMismatchError as ChecksumMismatchError
from pgdorm.migrate._catalog._errors import HistoryDivergenceError as HistoryDivergenceError
from pgdorm.migrate._catalog._errors import MigrationError as MigrationError
from pgdorm.migrate._catalog._errors import MigrationLockError as MigrationLockError
from pgdorm.migrate._catalog._from_pg import (
    Pass1Catalog as Pass1Catalog,
)
from pgdorm.migrate._catalog._from_pg import (
    build_cross_boundary_fk_select as build_cross_boundary_fk_select,
)
from pgdorm.migrate._catalog._from_pg import (
    enqueue_pass1_catalog as enqueue_pass1_catalog,
)
from pgdorm.migrate._catalog._from_pg import (
    find_live_cross_boundary_fks as find_live_cross_boundary_fks,
)
from pgdorm.migrate._catalog._from_pg import (
    finish_introspect_pass2 as finish_introspect_pass2,
)
from pgdorm.migrate._catalog._from_pg import introspect_schemas as introspect_schemas
from pgdorm.migrate._catalog._from_pg import (
    introspect_schemas_with_fks as introspect_schemas_with_fks,
)
from pgdorm.migrate._catalog._from_pg import (
    parse_cross_boundary_fk_rows as parse_cross_boundary_fk_rows,
)
from pgdorm.migrate._catalog._from_tables import snapshot_from_tables as snapshot_from_tables
from pgdorm.migrate._catalog._norm_types import PG_KEYWORDS as PG_KEYWORDS
from pgdorm.migrate._catalog._norm_types import (
    can_canon_index_opclasses as can_canon_index_opclasses,
)
from pgdorm.migrate._catalog._norm_types import (
    canonicalize_sql_expr_for_hash as canonicalize_sql_expr_for_hash,
)
from pgdorm.migrate._catalog._norm_types import (
    canonicalize_type_for_compare as canonicalize_type_for_compare,
)
from pgdorm.migrate._catalog._norm_types import normalize_collation as normalize_collation
from pgdorm.migrate._catalog._norm_types import normalize_on_delete as normalize_on_delete
from pgdorm.migrate._catalog._norm_types import normalize_opclass as normalize_opclass
from pgdorm.migrate._catalog._norm_types import normalize_pg_type as normalize_pg_type
from pgdorm.migrate._catalog._norm_types import normalize_sql_expr as normalize_sql_expr
from pgdorm.migrate._catalog._norm_types import (
    normalize_storage_param_value as normalize_storage_param_value,
)
from pgdorm.migrate._catalog._norm_types import parse_exclude_condef as parse_exclude_condef
from pgdorm.migrate._catalog._norm_types import parse_reloptions as parse_reloptions
from pgdorm.migrate._catalog._norm_types import sort_type_seeds as sort_type_seeds
from pgdorm.migrate._catalog._norm_types import split_type_schema as split_type_schema
from pgdorm.migrate._catalog._pg_catalog import PgAttrdef as PgAttrdef
from pgdorm.migrate._catalog._pg_catalog import PgAttribute as PgAttribute
from pgdorm.migrate._catalog._pg_catalog import PgAuthMembers as PgAuthMembers
from pgdorm.migrate._catalog._pg_catalog import PgClass as PgClass
from pgdorm.migrate._catalog._pg_catalog import PgCollation as PgCollation
from pgdorm.migrate._catalog._pg_catalog import PgConstraint as PgConstraint
from pgdorm.migrate._catalog._pg_catalog import PgDescription as PgDescription
from pgdorm.migrate._catalog._pg_catalog import PgExtension as PgExtension
from pgdorm.migrate._catalog._pg_catalog import PgIndex as PgIndex
from pgdorm.migrate._catalog._pg_catalog import PgInherits as PgInherits
from pgdorm.migrate._catalog._pg_catalog import PgNamespace as PgNamespace
from pgdorm.migrate._catalog._pg_catalog import PgPartitionedTable as PgPartitionedTable
from pgdorm.migrate._catalog._pg_catalog import PgPolicy as PgPolicy
from pgdorm.migrate._catalog._pg_catalog import PgProc as PgProc
from pgdorm.migrate._catalog._pg_catalog import PgRoles as PgRoles
from pgdorm.migrate._catalog._pg_catalog import PgStatActivity as PgStatActivity
from pgdorm.migrate._catalog._pg_catalog import (
    PgStatProgressCreateIndex as PgStatProgressCreateIndex,
)
from pgdorm.migrate._catalog._pg_catalog import PgTrigger as PgTrigger
from pgdorm.migrate._catalog._pooler import pooler_search_path as pooler_search_path
from pgdorm.migrate._catalog._snap_index import IndexSnapshot as IndexSnapshot
from pgdorm.migrate._catalog._snap_index import PartitionSnapshot as PartitionSnapshot
from pgdorm.migrate._catalog._snap_index import PolicySnapshot as PolicySnapshot
from pgdorm.migrate._catalog._snap_parts import CheckSnapshot as CheckSnapshot
from pgdorm.migrate._catalog._snap_parts import ColumnSnapshot as ColumnSnapshot
from pgdorm.migrate._catalog._snap_parts import ExcludeSnapshot as ExcludeSnapshot
from pgdorm.migrate._catalog._snap_parts import FkSnapshot as FkSnapshot
from pgdorm.migrate._catalog._snap_parts import TemporalSnapshot as TemporalSnapshot
from pgdorm.migrate._catalog._snap_parts import UniqueSnapshot as UniqueSnapshot
from pgdorm.migrate._catalog._snap_schema import GrantSnapshot as GrantSnapshot
from pgdorm.migrate._catalog._snap_schema import RoleSnapshot as RoleSnapshot
from pgdorm.migrate._catalog._snap_schema import SchemaSnapshot as SchemaSnapshot
from pgdorm.migrate._catalog._snap_schema import TableSnapshot as TableSnapshot
from pgdorm.migrate._catalog._snap_serde import to_json_value as to_json_value
from pgdorm.migrate._catalog._snapshots_hash import expand_privileges as expand_privileges
from pgdorm.migrate._catalog._types import PGDORM_SCHEMA as PGDORM_SCHEMA
from pgdorm.migrate._catalog._types import ConstraintPrecheckSpec as ConstraintPrecheckSpec
from pgdorm.migrate._catalog._types import CreateIndexDdlSpec as CreateIndexDdlSpec
from pgdorm.migrate._catalog._types import CrossBoundaryFk as CrossBoundaryFk
from pgdorm.migrate._catalog._types import DdlAction as DdlAction
from pgdorm.migrate._catalog._types import DriftError as DriftError
from pgdorm.migrate._catalog._types import DriftItem as DriftItem
from pgdorm.migrate._catalog._types import DriftReport as DriftReport
from pgdorm.migrate._catalog._types import HasEngineProto as HasEngineProto
from pgdorm.migrate._catalog._types import HasExtensionsProto as HasExtensionsProto
from pgdorm.migrate._catalog._types import HasGrantsProto as HasGrantsProto
from pgdorm.migrate._catalog._types import HasOpKind as HasOpKind
from pgdorm.migrate._catalog._types import HasRoleGrantsProto as HasRoleGrantsProto
from pgdorm.migrate._catalog._types import HasRolesProto as HasRolesProto
from pgdorm.migrate._catalog._types import HasSchemaAttr as HasSchemaAttr
from pgdorm.migrate._catalog._types import HasSearchPathProto as HasSearchPathProto
from pgdorm.migrate._catalog._types import HasTableAttr as HasTableAttr
from pgdorm.migrate._catalog._types import HasTablesProto as HasTablesProto
from pgdorm.migrate._catalog._types import HasTargetTableAttr as HasTargetTableAttr
from pgdorm.migrate._catalog._types import MigrationHazard as MigrationHazard
from pgdorm.migrate._catalog._types import MigrationPlan as MigrationPlan
from pgdorm.migrate._catalog._types import MigrationStep as MigrationStep
from pgdorm.migrate._catalog._types import NamedProto as NamedProto
from pgdorm.migrate._catalog._types import OperationDependency as OperationDependency
from pgdorm.migrate._catalog._types import PartitionedIndexTarget as PartitionedIndexTarget
from pgdorm.migrate._catalog._types import PlanOp as PlanOp
from pgdorm.migrate._catalog._types import PythonAction as PythonAction
from pgdorm.migrate._catalog._types import QueryAction as QueryAction
from pgdorm.migrate._catalog._types import StepAction as StepAction
from pgdorm.migrate._catalog._types import UnsafeMigrationError as UnsafeMigrationError
from pgdorm.migrate.enums import MigrationEventTypeEnum as MigrationEventTypeEnum
from pgdorm.migrate.enums import MigrationModeEnum as MigrationModeEnum
from pgdorm.migrate.enums import MigrationStatusEnum as MigrationStatusEnum
