"""Runtime execution layer: transactions, pipelines, read/write executors, DDL & RBAC."""

from pgdorm.runtime._exec._compile_wire import BEGIN_SILENT_WIRE_STMT as BEGIN_SILENT_WIRE_STMT
from pgdorm.runtime._exec._compile_wire import (
    ROLLBACK_SILENT_WIRE_STMT as ROLLBACK_SILENT_WIRE_STMT,
)
from pgdorm.runtime._exec._compile_wire import TxEnvelope as TxEnvelope
from pgdorm.runtime._exec._compile_wire import build_begin_sql as build_begin_sql
from pgdorm.runtime._exec._compile_wire import compiled_to_wire as compiled_to_wire
from pgdorm.runtime._exec._compile_wire import ddl_to_wire as ddl_to_wire
from pgdorm.runtime._exec._compile_wire import execute_create_database as execute_create_database
from pgdorm.runtime._exec._compile_wire import execute_create_schema as execute_create_schema
from pgdorm.runtime._exec._compile_wire import execute_drop_database as execute_drop_database
from pgdorm.runtime._exec._compile_wire import execute_drop_schema as execute_drop_schema
from pgdorm.runtime._exec._compile_wire import (
    execute_standalone_compiled as execute_standalone_compiled,
)
from pgdorm.runtime._exec._compile_wire import execute_standalone_ddl as execute_standalone_ddl
from pgdorm.runtime._exec._compile_wire import run_with_stale_retry as run_with_stale_retry
from pgdorm.runtime._exec._connection import Connection as Connection
from pgdorm.runtime._exec._ddl_ops import execute_attach_partition as execute_attach_partition
from pgdorm.runtime._exec._ddl_ops import execute_create_all as execute_create_all
from pgdorm.runtime._exec._ddl_ops import execute_create_partitions as execute_create_partitions
from pgdorm.runtime._exec._ddl_ops import execute_detach_partition as execute_detach_partition
from pgdorm.runtime._exec._ddl_ops import execute_drop_all as execute_drop_all
from pgdorm.runtime._exec._ddl_ops import execute_drop_partition as execute_drop_partition
from pgdorm.runtime._exec._ddl_ops import execute_simulate_scale as execute_simulate_scale
from pgdorm.runtime._exec._describe_runner import run_describe_on_pool as run_describe_on_pool
from pgdorm.runtime._exec._describe_runner import (
    run_describe_raw_on_pool as run_describe_raw_on_pool,
)
from pgdorm.runtime._exec._describe_runner import (
    run_verify_prepared_on_pool as run_verify_prepared_on_pool,
)
from pgdorm.runtime._exec._describe_runner import (
    run_verify_schema_on_pool as run_verify_schema_on_pool,
)
from pgdorm.runtime._exec._exec_api import _MISSING as _MISSING
from pgdorm.runtime._exec._exec_api import _ReadExecutor as _ReadExecutor
from pgdorm.runtime._exec._exec_api import _WriteExecutor as _WriteExecutor
from pgdorm.runtime._exec._exec_helpers import MissingErrorArg as MissingErrorArg
from pgdorm.runtime._exec._extensions import (
    extract_registry_extensions as extract_registry_extensions,
)
from pgdorm.runtime._exec._extensions import merge_extension_specs as merge_extension_specs
from pgdorm.runtime._exec._extensions import unpack_schema_targets as unpack_schema_targets
from pgdorm.runtime._exec._keyed_fixpoint import KeyedFixpointPlan as KeyedFixpointPlan
from pgdorm.runtime._exec._pipeline import Pipeline as Pipeline
from pgdorm.runtime._exec._pipeline import ReadPipeline as ReadPipeline
from pgdorm.runtime._exec._rbac_bootstrap import RbacBootstrapPlan as RbacBootstrapPlan
from pgdorm.runtime._exec._rbac_bootstrap import extract_registry_roles as extract_registry_roles
from pgdorm.runtime._exec._rbac_bootstrap import needs_rbac_bootstrap as needs_rbac_bootstrap
from pgdorm.runtime._exec._rbac_bootstrap import (
    plan_rbac_bootstrap_ddls as plan_rbac_bootstrap_ddls,
)
from pgdorm.runtime._exec._read_executor import check_one as check_one
from pgdorm.runtime._exec._read_executor import check_one_or_none as check_one_or_none
from pgdorm.runtime._exec._read_executor import compile_for_pool as compile_for_pool
from pgdorm.runtime._exec._read_executor import hydrate_result as hydrate_result
from pgdorm.runtime._exec._read_executor import run_explain_on_conn as run_explain_on_conn
from pgdorm.runtime._exec._read_executor import run_pool_json as run_pool_json
from pgdorm.runtime._exec._read_executor import run_pool_query as run_pool_query
from pgdorm.runtime._exec._read_executor import unpack_scalar_list as unpack_scalar_list
from pgdorm.runtime._exec._savepoint import run_retry_transaction as run_retry_transaction
from pgdorm.runtime._exec._stream import RowStream as RowStream
from pgdorm.runtime._exec._stream import stream_from_pool as stream_from_pool
from pgdorm.runtime._exec._tx import ReadTransaction as ReadTransaction
from pgdorm.runtime._exec._tx import Savepoint as Savepoint
from pgdorm.runtime._exec._tx import Transaction as Transaction
from pgdorm.runtime._exec._tx import _TxContext as _TxContext
from pgdorm.runtime._exec._tx_settings import (
    materialize_tx_local_settings as materialize_tx_local_settings,
)
from pgdorm.runtime._exec._tx_settings import merge_scoped_settings as merge_scoped_settings
from pgdorm.runtime._exec._tx_settings import prepare_scoped_tx_options as prepare_scoped_tx_options
from pgdorm.runtime._exec._tx_settings import prepare_tx_settings as prepare_tx_settings
from pgdorm.runtime._exec._tx_settings import resolve_tx_options as resolve_tx_options
from pgdorm.runtime._exec._write_executor import (
    _is_multi_row_capable_dml as _is_multi_row_capable_dml,
)
from pgdorm.runtime._exec._write_executor import compile_for_write as compile_for_write
from pgdorm.runtime._exec._write_executor import (
    reject_temp_delete_rows_in_tx_pooler as reject_temp_delete_rows_in_tx_pooler,
)
from pgdorm.runtime._exec._write_executor import (
    reject_temp_drop_copy_outside_tx as reject_temp_drop_copy_outside_tx,
)
from pgdorm.runtime._exec._write_executor import run_atomic_single_dml as run_atomic_single_dml
from pgdorm.runtime._exec._write_executor import run_copy_in_on_conn as run_copy_in_on_conn
from pgdorm.runtime._exec._write_executor import run_copy_in_standalone as run_copy_in_standalone
