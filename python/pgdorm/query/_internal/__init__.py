"""Internal query bridge imported exclusively by `pgdorm.runtime` and `pgdorm.migrate`."""

from pgdorm.query._clauses import FieldPostSpec as FieldPostSpec
from pgdorm.query._clauses import FlatIntoTarget as FlatIntoTarget
from pgdorm.query._clauses import NestedIncludeSlot as NestedIncludeSlot
from pgdorm.query._clauses import NestedIntoPlan as NestedIntoPlan
from pgdorm.query._clauses import NestedIntoTarget as NestedIntoTarget
from pgdorm.query._clauses import NestedScalarSlot as NestedScalarSlot
from pgdorm.query._clauses import TuplePostTarget as TuplePostTarget
from pgdorm.query._clauses import compile_pydantic_dict_validator as compile_pydantic_dict_validator
from pgdorm.query._clauses import compile_pydantic_list_validator as compile_pydantic_list_validator
from pgdorm.query._clauses import is_pydantic_row_model as is_pydantic_row_model
from pgdorm.query._clauses import split_union_members as split_union_members
from pgdorm.query._compile import APPEND_ONLY_FUNCTION_BODY as APPEND_ONLY_FUNCTION_BODY
from pgdorm.query._compile import APPEND_ONLY_FUNCTION_NAME as APPEND_ONLY_FUNCTION_NAME
from pgdorm.query._compile import BranchSpec as BranchSpec
from pgdorm.query._compile import CollationDdlOptions as CollationDdlOptions
from pgdorm.query._compile import CompiledDdl as CompiledDdl
from pgdorm.query._compile import CopyInPayload as CopyInPayload
from pgdorm.query._compile import FkAddTarget as FkAddTarget
from pgdorm.query._compile import FkDdlOptions as FkDdlOptions
from pgdorm.query._compile import Ident as Ident
from pgdorm.query._compile import KeyedFixpointPlan as KeyedFixpointPlan
from pgdorm.query._compile import PreparedProbe as PreparedProbe
from pgdorm.query._compile import QualIdent as QualIdent
from pgdorm.query._compile import Sql as Sql
from pgdorm.query._compile import SqlJoin as SqlJoin
from pgdorm.query._compile import SqlLit as SqlLit
from pgdorm.query._compile import append_only_row_trigger_name as append_only_row_trigger_name
from pgdorm.query._compile import (
    append_only_truncate_trigger_name as append_only_truncate_trigger_name,
)
from pgdorm.query._compile import build_keyed_fixpoint_plan as build_keyed_fixpoint_plan
from pgdorm.query._compile import compile_attach_partition as compile_attach_partition
from pgdorm.query._compile import compile_constraint_precheck as compile_constraint_precheck
from pgdorm.query._compile import compile_create_partition as compile_create_partition
from pgdorm.query._compile import compile_detach_partition as compile_detach_partition
from pgdorm.query._compile import compile_lock_table_batch as compile_lock_table_batch
from pgdorm.query._compile import compile_stage_batch as compile_stage_batch
from pgdorm.query._compile import compile_statement as compile_statement
from pgdorm.query._compile import compile_sync_identity_sequence as compile_sync_identity_sequence
from pgdorm.query._compile import compile_type_table_seed as compile_type_table_seed
from pgdorm.query._compile import (
    ensure_coverage_hooks_registered as ensure_coverage_hooks_registered,
)
from pgdorm.query._compile import extract_coverage_cols as extract_coverage_cols
from pgdorm.query._compile import extract_unprobeable_ack_reason as extract_unprobeable_ack_reason
from pgdorm.query._compile import format_column_def as format_column_def
from pgdorm.query._compile import format_constraint_prefix as format_constraint_prefix
from pgdorm.query._compile import format_cte_block as format_cte_block
from pgdorm.query._compile import format_ddl_drop as format_ddl_drop
from pgdorm.query._compile import format_exists_probe as format_exists_probe
from pgdorm.query._compile import format_period_cols as format_period_cols
from pgdorm.query._compile import format_probe_array_cte as format_probe_array_cte
from pgdorm.query._compile import format_set_clause as format_set_clause
from pgdorm.query._compile import format_unnest_with_ordinality as format_unnest_with_ordinality
from pgdorm.query._compile import hydration_target as hydration_target
from pgdorm.query._compile import prepare_copy_in as prepare_copy_in
from pgdorm.query._compile import registered_prepared_queries as registered_prepared_queries
from pgdorm.query._compile import render_sql_template as render_sql_template
from pgdorm.query._compile import resolve_partition_target as resolve_partition_target
from pgdorm.query._compile import table_not_null_cols as table_not_null_cols
from pgdorm.query._compile import table_range_cols as table_range_cols
from pgdorm.query._compile import target_table_of as target_table_of
from pgdorm.query._compile import validate_keyed_state_table as validate_keyed_state_table
