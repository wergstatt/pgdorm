"""Layer 2 of `pgdorm.model`: table constraints, RBAC/RLS rules, resolution, and validation."""

from pgdorm.model._rules._constraints import (
    Check,
    Exclude,
    ForeignKey,
    Index,
    IndexCol,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
)
from pgdorm.model._rules._ext import required_extension_specs, required_extensions
from pgdorm.model._rules._fk_lint import (
    check_col_owner as _check_col_owner,
)
from pgdorm.model._rules._fk_lint import (
    check_nullable_unique as _check_nullable_unique,
)
from pgdorm.model._rules._fk_lint import (
    merge_extensions as _merge_extensions,
)
from pgdorm.model._rules._fk_lint import (
    resolve_target_owner_and_col as _resolve_target_owner_and_col,
)
from pgdorm.model._rules._fk_lint import (
    validate_fk_col_name as _validate_fk_col_name,
)
from pgdorm.model._rules._fk_lint import (
    validate_fk_col_type as _validate_fk_col_type,
)
from pgdorm.model._rules._ir import (
    ColumnIrSpec,
    DiscriminatedRootInfo,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from pgdorm.model._rules._lookup import constraint_name, index_name
from pgdorm.model._rules._partitions import (
    ExternalPartition,
    Generated,
    PartitionBounds,
    PartitionBy,
    TableConstraint,
)
from pgdorm.model._rules._policy_resolve import resolve_policies
from pgdorm.model._rules._rbac import (
    Grant,
    Policy,
    PolicyOf,
    ResolvedPolicy,
    Role,
    policy_of,
)
from pgdorm.model._rules._resolve import (
    format_index_details as _format_index_details,
)
from pgdorm.model._rules._resolve import resolve_constraints
from pgdorm.model._rules._table_info import (
    RESOLVED_CONSTRAINT_SYNC_FIELDS,
    TYPE_TABLE_BASE_SYNC_FIELDS,
    HasTables,
    TableInfo,
    freeze_table_meta,
    set_table_meta,
    sync_dunder_write,
    table_info,
    try_table_info,
)
from pgdorm.model._rules._validate import order_tables_for_ddl, validate_schema_set

__all__ = [
    "RESOLVED_CONSTRAINT_SYNC_FIELDS",
    "TYPE_TABLE_BASE_SYNC_FIELDS",
    "Check",
    "ColumnIrSpec",
    "DiscriminatedRootInfo",
    "Exclude",
    "ExternalPartition",
    "ForeignKey",
    "Generated",
    "Grant",
    "HasTables",
    "Index",
    "IndexCol",
    "PartitionBounds",
    "PartitionBy",
    "Policy",
    "PolicyOf",
    "ResolvedCheck",
    "ResolvedExclude",
    "ResolvedForeignKey",
    "ResolvedIndex",
    "ResolvedPolicy",
    "ResolvedTemporal",
    "ResolvedUnique",
    "Role",
    "TableConstraint",
    "TableInfo",
    "TableIrSpec",
    "TemporalForeignKey",
    "TemporalUnique",
    "Unique",
    "_check_col_owner",
    "_check_nullable_unique",
    "_format_index_details",
    "_merge_extensions",
    "_resolve_target_owner_and_col",
    "_validate_fk_col_name",
    "_validate_fk_col_type",
    "constraint_name",
    "freeze_table_meta",
    "index_name",
    "order_tables_for_ddl",
    "policy_of",
    "required_extension_specs",
    "required_extensions",
    "resolve_constraints",
    "resolve_policies",
    "set_table_meta",
    "sync_dunder_write",
    "table_info",
    "try_table_info",
    "validate_schema_set",
]
