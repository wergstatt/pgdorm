"""Internal compiler/runtime bridge consumed only by `pgdorm.runtime` and `pgdorm.migrate`."""

from pgdorm.query._ast import (
    build_keyed_fixpoint_plan,
    target_table_of,
    validate_keyed_state_table,
)
from pgdorm.query._clauses import (
    compile_pydantic_tuple_validator,
    table_has_covered_unique_key,
)
from pgdorm.query._compile import (
    CopyInPayload,
    compile_attach_partition,
    compile_create_partition,
    compile_create_partitions,
    compile_detach_partition,
    compile_lock_table_batch,
    compile_stage_batch,
    compile_statement,
    compile_type_table_seed,
    extract_coverage_cols,
    extract_coverage_meta,
    extract_not_null_cols,
    extract_unprobeable_ack_reason,
    hydration_target,
    prepare_copy_in,
    registered_prepared_queries,
    resolve_partition_target,
    table_not_null_cols,
    table_range_cols,
)

__all__ = [
    "CopyInPayload",
    "build_keyed_fixpoint_plan",
    "compile_attach_partition",
    "compile_create_partition",
    "compile_create_partitions",
    "compile_detach_partition",
    "compile_lock_table_batch",
    "compile_pydantic_tuple_validator",
    "compile_stage_batch",
    "compile_statement",
    "compile_type_table_seed",
    "extract_coverage_cols",
    "extract_coverage_meta",
    "extract_not_null_cols",
    "extract_unprobeable_ack_reason",
    "hydration_target",
    "prepare_copy_in",
    "registered_prepared_queries",
    "resolve_partition_target",
    "table_has_covered_unique_key",
    "table_not_null_cols",
    "table_range_cols",
    "target_table_of",
    "validate_keyed_state_table",
]
