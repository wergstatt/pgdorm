"""Canonical PG 18/19 SQL & DDL compiler subpackage (`pgdorm.query._compile`)."""

from pgdorm.model import register_policy_subquery_compiler
from pgdorm.query._compile._bind import coerce_bind_value, infer_pg_type_from_value
from pgdorm.query._compile._compile import (
    compile,
    compile_bound_query,
    compile_prepared_template,
    compile_statement,
    hydration_target,
    target_table_of,
)
from pgdorm.query._compile._compile_json import compile_server_json
from pgdorm.query._compile._compiled import (
    CompiledQuery,
    CopyInPayload,
    KeyedFixpointPlan,
    register_coverage_hooks,
    register_server_json_compiler,
)
from pgdorm.query._compile._cov_meta import (
    extract_coverage_cols,
    extract_coverage_meta,
    extract_not_null_cols,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.query._compile._coverage_extract import (
    attach_compiled_probe,
    inspect_compiled_coverage,
)
from pgdorm.query._compile._coverage_types import BranchSpec, PreparedProbe
from pgdorm.query._compile._ddl import CompiledDdl
from pgdorm.query._compile._ddl_alter import CollationDdlOptions, FkDdlOptions, IndexDdlOptions
from pgdorm.query._compile._ddl_table_ops import FkAddTarget
from pgdorm.query._compile._helpers import (
    build_keyed_fixpoint_plan,
    compile_attach_partition,
    compile_create_partition,
    compile_create_partitions,
    compile_detach_partition,
    compile_lock_table_batch,
    compile_stage_batch,
    compile_type_table_seed,
    prepare_copy_in,
    resolve_partition_target,
    validate_keyed_state_table,
)
from pgdorm.query._compile._policy_subquery import compile_policy_subquery
from pgdorm.query._compile._prepare import (
    BoundQuery,
    PreparedQuery,
    ReadBoundQuery,
    ReadPreparedQuery,
    prepare,
    registered_prepared_queries,
)
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._sql_fmt import (
    Ident,
    QualIdent,
    Sql,
    SqlJoin,
    SqlLit,
    format_constraint_prefix,
    format_cte_block,
    format_ddl_drop,
    format_exists_probe,
    format_period_cols,
    format_probe_array_cte,
    format_set_clause,
    format_unnest_with_ordinality,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter, indent_sql

register_policy_subquery_compiler(compile_policy_subquery)
register_coverage_hooks(inspect_compiled_coverage, attach_compiled_probe)
register_server_json_compiler(compile_server_json)

__all__ = [
    "BoundQuery",
    "BranchSpec",
    "CollationDdlOptions",
    "CompiledDdl",
    "CompiledQuery",
    "CopyInPayload",
    "FkAddTarget",
    "FkDdlOptions",
    "Ident",
    "IndexDdlOptions",
    "KeyedFixpointPlan",
    "PreparedProbe",
    "PreparedQuery",
    "QualIdent",
    "ReadBoundQuery",
    "ReadPreparedQuery",
    "Sql",
    "SqlJoin",
    "SqlLit",
    "SqlWriter",
    "build_keyed_fixpoint_plan",
    "coerce_bind_value",
    "compile",
    "compile_attach_partition",
    "compile_bound_query",
    "compile_create_partition",
    "compile_create_partitions",
    "compile_detach_partition",
    "compile_lock_table_batch",
    "compile_prepared_template",
    "compile_stage_batch",
    "compile_statement",
    "compile_type_table_seed",
    "compute_shape_hash",
    "extract_coverage_cols",
    "extract_coverage_meta",
    "extract_not_null_cols",
    "extract_unprobeable_ack_reason",
    "format_constraint_prefix",
    "format_cte_block",
    "format_ddl_drop",
    "format_exists_probe",
    "format_period_cols",
    "format_probe_array_cte",
    "format_set_clause",
    "format_unnest_with_ordinality",
    "hydration_target",
    "indent_sql",
    "infer_pg_type_from_value",
    "prepare",
    "prepare_copy_in",
    "registered_prepared_queries",
    "render_sql_template",
    "resolve_partition_target",
    "table_not_null_cols",
    "table_range_cols",
    "target_table_of",
    "validate_keyed_state_table",
]
