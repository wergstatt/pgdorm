"""Canonical PG 18/19 SQL & DDL compiler subpackage (`pgdorm.query._compile`)."""

from pgdorm.model import register_policy_subquery_compiler
from pgdorm.query._compile._bind import coerce_bind_value as coerce_bind_value
from pgdorm.query._compile._bind import infer_pg_type_from_value as infer_pg_type_from_value
from pgdorm.query._compile._compile import compile as compile
from pgdorm.query._compile._compile import compile_statement as compile_statement
from pgdorm.query._compile._compile import hydration_target as hydration_target
from pgdorm.query._compile._compile_core import target_table_of as target_table_of
from pgdorm.query._compile._compile_json import compile_server_json
from pgdorm.query._compile._compiled import CompiledQuery as CompiledQuery
from pgdorm.query._compile._compiled import CopyInPayload as CopyInPayload
from pgdorm.query._compile._compiled import KeyedFixpointPlan as KeyedFixpointPlan
from pgdorm.query._compile._compiled import (
    register_coverage_hooks,
    register_server_json_compiler,
)
from pgdorm.query._compile._cov_meta import extract_coverage_cols as extract_coverage_cols
from pgdorm.query._compile._cov_meta import (
    extract_unprobeable_ack_reason as extract_unprobeable_ack_reason,
)
from pgdorm.query._compile._cov_meta import table_not_null_cols as table_not_null_cols
from pgdorm.query._compile._cov_meta import table_range_cols as table_range_cols
from pgdorm.query._compile._coverage_types import BranchSpec as BranchSpec
from pgdorm.query._compile._coverage_types import PreparedProbe as PreparedProbe
from pgdorm.query._compile._ddl import CompiledDdl as CompiledDdl
from pgdorm.query._compile._ddl_alter import CollationDdlOptions as CollationDdlOptions
from pgdorm.query._compile._ddl_alter import FkDdlOptions as FkDdlOptions
from pgdorm.query._compile._ddl_rbac import APPEND_ONLY_FUNCTION_BODY as APPEND_ONLY_FUNCTION_BODY
from pgdorm.query._compile._ddl_rbac import APPEND_ONLY_FUNCTION_NAME as APPEND_ONLY_FUNCTION_NAME
from pgdorm.query._compile._ddl_rbac import (
    append_only_row_trigger_name as append_only_row_trigger_name,
)
from pgdorm.query._compile._ddl_rbac import (
    append_only_truncate_trigger_name as append_only_truncate_trigger_name,
)
from pgdorm.query._compile._ddl_table import format_column_def as format_column_def
from pgdorm.query._compile._ddl_table_ops import FkAddTarget as FkAddTarget
from pgdorm.query._compile._helpers import build_keyed_fixpoint_plan as build_keyed_fixpoint_plan
from pgdorm.query._compile._helpers import compile_attach_partition as compile_attach_partition
from pgdorm.query._compile._helpers import (
    compile_constraint_precheck as compile_constraint_precheck,
)
from pgdorm.query._compile._helpers import compile_create_partition as compile_create_partition
from pgdorm.query._compile._helpers import compile_detach_partition as compile_detach_partition
from pgdorm.query._compile._helpers import compile_lock_table_batch as compile_lock_table_batch
from pgdorm.query._compile._helpers import compile_stage_batch as compile_stage_batch
from pgdorm.query._compile._helpers import (
    compile_sync_identity_sequence as compile_sync_identity_sequence,
)
from pgdorm.query._compile._helpers import compile_type_table_seed as compile_type_table_seed
from pgdorm.query._compile._helpers import prepare_copy_in as prepare_copy_in
from pgdorm.query._compile._helpers import resolve_partition_target as resolve_partition_target
from pgdorm.query._compile._helpers import validate_keyed_state_table as validate_keyed_state_table
from pgdorm.query._compile._policy_subquery import compile_policy_subquery
from pgdorm.query._compile._prepare import BoundQuery as BoundQuery
from pgdorm.query._compile._prepare import PreparedQuery as PreparedQuery
from pgdorm.query._compile._prepare import ReadBoundQuery as ReadBoundQuery
from pgdorm.query._compile._prepare import ReadPreparedQuery as ReadPreparedQuery
from pgdorm.query._compile._prepare import prepare as prepare
from pgdorm.query._compile._prepare import (
    registered_prepared_queries as registered_prepared_queries,
)
from pgdorm.query._compile._shape_hash import compute_shape_hash as compute_shape_hash
from pgdorm.query._compile._sql_fmt import Ident as Ident
from pgdorm.query._compile._sql_fmt import QualIdent as QualIdent
from pgdorm.query._compile._sql_fmt import Sql as Sql
from pgdorm.query._compile._sql_fmt import SqlJoin as SqlJoin
from pgdorm.query._compile._sql_fmt import SqlLit as SqlLit
from pgdorm.query._compile._sql_fmt import format_constraint_prefix as format_constraint_prefix
from pgdorm.query._compile._sql_fmt import format_cte_block as format_cte_block
from pgdorm.query._compile._sql_fmt import format_ddl_drop as format_ddl_drop
from pgdorm.query._compile._sql_fmt import format_exists_probe as format_exists_probe
from pgdorm.query._compile._sql_fmt import format_period_cols as format_period_cols
from pgdorm.query._compile._sql_fmt import format_probe_array_cte as format_probe_array_cte
from pgdorm.query._compile._sql_fmt import format_set_clause as format_set_clause
from pgdorm.query._compile._sql_fmt import (
    format_unnest_with_ordinality as format_unnest_with_ordinality,
)
from pgdorm.query._compile._sql_fmt import render_sql_template as render_sql_template
from pgdorm.query._compile._writer import SqlWriter as SqlWriter
from pgdorm.query._compile._writer import indent_sql as indent_sql

register_policy_subquery_compiler(compile_policy_subquery)
register_server_json_compiler(compile_server_json)


def ensure_coverage_hooks_registered() -> None:
    """Lazily register `@sql-cov` inspection & shadow-probe hooks on `CompiledQuery`."""
    from pgdorm.query._compile import _coverage_extract as ce  # noqa: PLC0415

    register_coverage_hooks(ce.inspect_compiled_coverage, ce.attach_compiled_probe)
