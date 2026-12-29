"""Runtime execution layer: transactions, pipelines, read/write executors, DDL & RBAC."""

from pgdorm.runtime._exec._compile_wire import (
    BEGIN_SILENT_WIRE_STMT,
    ROLLBACK_SILENT_WIRE_STMT,
    TxEnvelope,
    build_begin_sql,
    compiled_to_wire,
    ddl_to_wire,
    execute_create_database,
    execute_create_schema,
    execute_drop_database,
    execute_drop_schema,
    execute_standalone_compiled,
    execute_standalone_ddl,
    run_with_stale_retry,
)
from pgdorm.runtime._exec._connection import Connection
from pgdorm.runtime._exec._ddl_ops import (
    execute_attach_partition,
    execute_create_all,
    execute_create_partitions,
    execute_detach_partition,
    execute_drop_all,
    execute_simulate_scale,
)
from pgdorm.runtime._exec._describe_runner import (
    run_describe_on_pool,
    run_describe_raw_on_pool,
    run_verify_prepared_on_pool,
    run_verify_schema_on_pool,
)
from pgdorm.runtime._exec._exec_api import _MISSING, _ReadExecutor, _WriteExecutor
from pgdorm.runtime._exec._exec_helpers import MissingErrorArg
from pgdorm.runtime._exec._extensions import (
    extract_registry_extensions,
    merge_extension_specs,
    unpack_schema_targets,
)
from pgdorm.runtime._exec._keyed_fixpoint import KeyedFixpointPlan
from pgdorm.runtime._exec._pipeline import Pipeline, ReadPipeline
from pgdorm.runtime._exec._rbac_bootstrap import (
    RbacBootstrapPlan,
    extract_registry_roles,
    needs_rbac_bootstrap,
    plan_rbac_bootstrap_ddls,
)
from pgdorm.runtime._exec._read_executor import (
    check_one,
    check_one_or_none,
    compile_for_pool,
    hydrate_result,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    unpack_scalar_list,
)
from pgdorm.runtime._exec._savepoint import run_retry_transaction
from pgdorm.runtime._exec._stream import RowStream, stream_from_pool
from pgdorm.runtime._exec._tx import ReadTransaction, Savepoint, Transaction, _TxContext
from pgdorm.runtime._exec._tx_settings import (
    materialize_tx_local_settings,
    merge_scoped_settings,
    prepare_scoped_tx_options,
    prepare_tx_settings,
    resolve_tx_options,
)
from pgdorm.runtime._exec._write_executor import (
    _is_multi_row_capable_dml,
    compile_for_write,
    reject_temp_delete_rows_in_tx_pooler,
    reject_temp_drop_copy_outside_tx,
    run_atomic_single_dml,
    run_copy_in_on_conn,
    run_copy_in_standalone,
)

__all__ = [
    "BEGIN_SILENT_WIRE_STMT",
    "ROLLBACK_SILENT_WIRE_STMT",
    "_MISSING",
    "Connection",
    "KeyedFixpointPlan",
    "MissingErrorArg",
    "Pipeline",
    "RbacBootstrapPlan",
    "ReadPipeline",
    "ReadTransaction",
    "RowStream",
    "Savepoint",
    "Transaction",
    "TxEnvelope",
    "_ReadExecutor",
    "_TxContext",
    "_WriteExecutor",
    "_is_multi_row_capable_dml",
    "build_begin_sql",
    "check_one",
    "check_one_or_none",
    "compile_for_pool",
    "compile_for_write",
    "compiled_to_wire",
    "ddl_to_wire",
    "execute_attach_partition",
    "execute_create_all",
    "execute_create_database",
    "execute_create_partitions",
    "execute_create_schema",
    "execute_detach_partition",
    "execute_drop_all",
    "execute_drop_database",
    "execute_drop_schema",
    "execute_simulate_scale",
    "execute_standalone_compiled",
    "execute_standalone_ddl",
    "extract_registry_extensions",
    "extract_registry_roles",
    "hydrate_result",
    "materialize_tx_local_settings",
    "merge_extension_specs",
    "merge_scoped_settings",
    "needs_rbac_bootstrap",
    "plan_rbac_bootstrap_ddls",
    "prepare_scoped_tx_options",
    "prepare_tx_settings",
    "reject_temp_delete_rows_in_tx_pooler",
    "reject_temp_drop_copy_outside_tx",
    "resolve_tx_options",
    "run_atomic_single_dml",
    "run_copy_in_on_conn",
    "run_copy_in_standalone",
    "run_describe_on_pool",
    "run_describe_raw_on_pool",
    "run_explain_on_conn",
    "run_pool_json",
    "run_pool_query",
    "run_retry_transaction",
    "run_verify_prepared_on_pool",
    "run_verify_schema_on_pool",
    "run_with_stale_retry",
    "stream_from_pool",
    "unpack_scalar_list",
    "unpack_schema_targets",
]
