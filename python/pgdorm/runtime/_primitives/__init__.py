"""Lowest runtime layer: psycopg 3.3+ driver, PG 18/19 codecs, errors, options, trace, hydration."""

from pgdorm.runtime._primitives._codecs_oids import BINARY_CAPABLE_OIDS as BINARY_CAPABLE_OIDS
from pgdorm.runtime._primitives._codecs_oids import STALE_PLAN_SQLSTATES as STALE_PLAN_SQLSTATES
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name as oid_for_pg_type_name
from pgdorm.runtime._primitives._codecs_oids import resolve_param_oids as resolve_param_oids
from pgdorm.runtime._primitives._describe import DescribedColumn as DescribedColumn
from pgdorm.runtime._primitives._describe import ParamDesc as ParamDesc
from pgdorm.runtime._primitives._describe import PreparedContractIssue as PreparedContractIssue
from pgdorm.runtime._primitives._describe import PreparedVerifyReport as PreparedVerifyReport
from pgdorm.runtime._primitives._describe import QueryDescription as QueryDescription
from pgdorm.runtime._primitives._describe import RawDescribeOutcome as RawDescribeOutcome
from pgdorm.runtime._primitives._describe import (
    describe_wire_statements as describe_wire_statements,
)
from pgdorm.runtime._primitives._describe import parse_describe_group as parse_describe_group
from pgdorm.runtime._primitives._driver_conn import PgConnection as PgConnection
from pgdorm.runtime._primitives._driver_conn import PgConnOptions as PgConnOptions
from pgdorm.runtime._primitives._driver_conn import build_connect_conninfo as build_connect_conninfo
from pgdorm.runtime._primitives._driver_conn import merge_startup_options as merge_startup_options
from pgdorm.runtime._primitives._driver_listener import RawListener as RawListener
from pgdorm.runtime._primitives._driver_listener import (
    backend_pid_wire_stmt as backend_pid_wire_stmt,
)
from pgdorm.runtime._primitives._driver_listener import (
    extract_live_backend_pid as extract_live_backend_pid,
)
from pgdorm.runtime._primitives._driver_stream import stream_query_batches as stream_query_batches
from pgdorm.runtime._primitives._engine import PoolEngine as PoolEngine
from pgdorm.runtime._primitives._engine import format_search_path as format_search_path
from pgdorm.runtime._primitives._errors import AdminShutdownError as AdminShutdownError
from pgdorm.runtime._primitives._errors import CheckViolationError as CheckViolationError
from pgdorm.runtime._primitives._errors import ConnectionLostError as ConnectionLostError
from pgdorm.runtime._primitives._errors import (
    DatumVersionMismatchError as DatumVersionMismatchError,
)
from pgdorm.runtime._primitives._errors import DeadlockDetectedError as DeadlockDetectedError
from pgdorm.runtime._primitives._errors import ExclusionViolationError as ExclusionViolationError
from pgdorm.runtime._primitives._errors import ForeignKeyViolationError as ForeignKeyViolationError
from pgdorm.runtime._primitives._errors import (
    InFailedSqlTransactionError as InFailedSqlTransactionError,
)
from pgdorm.runtime._primitives._errors import (
    InsufficientPrivilegeError as InsufficientPrivilegeError,
)
from pgdorm.runtime._primitives._errors import IntegrityError as IntegrityError
from pgdorm.runtime._primitives._errors import LockNotAvailableError as LockNotAvailableError
from pgdorm.runtime._primitives._errors import NotNullViolationError as NotNullViolationError
from pgdorm.runtime._primitives._errors import OnCommitError as OnCommitError
from pgdorm.runtime._primitives._errors import OutcomeUnknownError as OutcomeUnknownError
from pgdorm.runtime._primitives._errors import PoolTimeoutError as PoolTimeoutError
from pgdorm.runtime._primitives._errors import PostgresError as PostgresError
from pgdorm.runtime._primitives._errors import QueryCanceledError as QueryCanceledError
from pgdorm.runtime._primitives._errors import ReadOnlyTransactionError as ReadOnlyTransactionError
from pgdorm.runtime._primitives._errors import RestrictViolationError as RestrictViolationError
from pgdorm.runtime._primitives._errors import RetryablePgError as RetryablePgError
from pgdorm.runtime._primitives._errors import (
    SerializationFailureError as SerializationFailureError,
)
from pgdorm.runtime._primitives._errors import StreamInterruptedError as StreamInterruptedError
from pgdorm.runtime._primitives._errors import SubtransactionLimitError as SubtransactionLimitError
from pgdorm.runtime._primitives._errors import TooManyRequestsError as TooManyRequestsError
from pgdorm.runtime._primitives._errors import TransactionTimeoutError as TransactionTimeoutError
from pgdorm.runtime._primitives._errors import UndefinedColumnError as UndefinedColumnError
from pgdorm.runtime._primitives._errors import UndefinedTableError as UndefinedTableError
from pgdorm.runtime._primitives._errors import UniqueViolationError as UniqueViolationError
from pgdorm.runtime._primitives._errors import WireTimeoutError as WireTimeoutError
from pgdorm.runtime._primitives._errors import WireTransportError as WireTransportError
from pgdorm.runtime._primitives._errors import (
    outcome_unknown_on_commit as outcome_unknown_on_commit,
)
from pgdorm.runtime._primitives._errors import pg_error_from_fields as pg_error_from_fields
from pgdorm.runtime._primitives._errors import reraise_commit_error as reraise_commit_error
from pgdorm.runtime._primitives._errors import reraise_wire_error as reraise_wire_error
from pgdorm.runtime._primitives._errors import sqlstate_of as sqlstate_of
from pgdorm.runtime._primitives._errors import translate_wire_error as translate_wire_error
from pgdorm.runtime._primitives._explain import ExplainPlan as ExplainPlan
from pgdorm.runtime._primitives._explain import PlanNode as PlanNode
from pgdorm.runtime._primitives._explain import parse_explain_plan as parse_explain_plan
from pgdorm.runtime._primitives._hydrate import hydrate_decoded_rows as hydrate_decoded_rows
from pgdorm.runtime._primitives._hydrate import hydrate_rows as hydrate_rows
from pgdorm.runtime._primitives._hydrate import rows_to_json_bytes as rows_to_json_bytes
from pgdorm.runtime._primitives._hydrate import (
    table_row_factory_for_target as table_row_factory_for_target,
)
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import (
    check_table_column_oid_drift as check_table_column_oid_drift,
)
from pgdorm.runtime._primitives._listen import Channel as Channel
from pgdorm.runtime._primitives._listen import ListenGap as ListenGap
from pgdorm.runtime._primitives._listen import Notification as Notification
from pgdorm.runtime._primitives._listen import build_payload_decoder as build_payload_decoder
from pgdorm.runtime._primitives._listen import encode_notify_payload as encode_notify_payload
from pgdorm.runtime._primitives._listen import require_channel as require_channel
from pgdorm.runtime._primitives._listen import resolve_listen as resolve_listen
from pgdorm.runtime._primitives._listen import resolve_notify as resolve_notify
from pgdorm.runtime._primitives._listen import validate_channel_name as validate_channel_name
from pgdorm.runtime._primitives._options import MISSING_ARG as MISSING_ARG
from pgdorm.runtime._primitives._options import AdvisoryLockKey as AdvisoryLockKey
from pgdorm.runtime._primitives._options import AfterConnectHook as AfterConnectHook
from pgdorm.runtime._primitives._options import (
    DeferConstraintTarget as DeferConstraintTarget,
)
from pgdorm.runtime._primitives._options import DoctorCheck as DoctorCheck
from pgdorm.runtime._primitives._options import DoctorReport as DoctorReport
from pgdorm.runtime._primitives._options import DualPoolStats as DualPoolStats
from pgdorm.runtime._primitives._options import DurationArg as DurationArg
from pgdorm.runtime._primitives._options import ExplainOptions as ExplainOptions
from pgdorm.runtime._primitives._options import ExplainPolicy as ExplainPolicy
from pgdorm.runtime._primitives._options import KeyedFixpointResult as KeyedFixpointResult
from pgdorm.runtime._primitives._options import LocalSettings as LocalSettings
from pgdorm.runtime._primitives._options import PasswordProvider as PasswordProvider
from pgdorm.runtime._primitives._options import PgKeyValue as PgKeyValue
from pgdorm.runtime._primitives._options import PoolConfig as PoolConfig
from pgdorm.runtime._primitives._options import PoolStats as PoolStats
from pgdorm.runtime._primitives._options import RetryPolicy as RetryPolicy
from pgdorm.runtime._primitives._options import SettingValue as SettingValue
from pgdorm.runtime._primitives._options import TelemetryHook as TelemetryHook
from pgdorm.runtime._primitives._options import TxOptions as TxOptions
from pgdorm.runtime._primitives._options import WireFlushInfo as WireFlushInfo
from pgdorm.runtime._primitives._options import duration_to_seconds as duration_to_seconds
from pgdorm.runtime._primitives._options import engine_version as engine_version
from pgdorm.runtime._primitives._options import format_timeout_ms as format_timeout_ms
from pgdorm.runtime._primitives._options import min_postgres_version as min_postgres_version
from pgdorm.runtime._primitives._options import (
    resolve_deferred_fk_constraints as resolve_deferred_fk_constraints,
)
from pgdorm.runtime._primitives._options import validate_duration as validate_duration
from pgdorm.runtime._primitives._options import validate_positive_int as validate_positive_int
from pgdorm.runtime._primitives._partition_verify import (
    resolve_partition_schema_name as resolve_partition_schema_name,
)
from pgdorm.runtime._primitives._partition_verify import (
    verify_existing_partition_parents as verify_existing_partition_parents,
)
from pgdorm.runtime._primitives._partition_verify import (
    verify_probed_partition_bounds as verify_probed_partition_bounds,
)
from pgdorm.runtime._primitives._pipe_handle import MissingErrorArg as MissingErrorArg
from pgdorm.runtime._primitives._pipe_handle import PipeHandle as PipeHandle
from pgdorm.runtime._primitives._pipe_handle import QueryErrorContext as QueryErrorContext
from pgdorm.runtime._primitives._pipe_handle import build_missing_error as build_missing_error
from pgdorm.runtime._primitives._pipe_handle import extract_scalar_row as extract_scalar_row
from pgdorm.runtime._primitives._pipe_handle import format_cardinality_msg as format_cardinality_msg
from pgdorm.runtime._primitives._pipe_handle import require_cardinality as require_cardinality
from pgdorm.runtime._primitives._row_program import hydrate as hydrate
from pgdorm.runtime._primitives._row_program import row_maker as row_maker
from pgdorm.runtime._primitives._shortcuts import VersionedWritePlan as VersionedWritePlan
from pgdorm.runtime._primitives._shortcuts import (
    build_advisory_lock_stmt as build_advisory_lock_stmt,
)
from pgdorm.runtime._primitives._shortcuts import build_delete_plan as build_delete_plan
from pgdorm.runtime._primitives._shortcuts import build_insert_many_stmt as build_insert_many_stmt
from pgdorm.runtime._primitives._shortcuts import build_insert_stmt as build_insert_stmt
from pgdorm.runtime._primitives._shortcuts import build_notify_stmt as build_notify_stmt
from pgdorm.runtime._primitives._shortcuts import build_update_plan as build_update_plan
from pgdorm.runtime._primitives._shortcuts import is_insert_row_sequence as is_insert_row_sequence
from pgdorm.runtime._primitives._shortcuts import prepare_exists_query as prepare_exists_query
from pgdorm.runtime._primitives._shortcuts import prepare_get_query as prepare_get_query
from pgdorm.runtime._primitives._trace import HasPoolId as HasPoolId
from pgdorm.runtime._primitives._trace import NPlusOnePattern as NPlusOnePattern
from pgdorm.runtime._primitives._trace import Trace as Trace
from pgdorm.runtime._primitives._trace import TraceRecorder as TraceRecorder
from pgdorm.runtime._primitives._trace import active_tx_meta as active_tx_meta
from pgdorm.runtime._primitives._trace import current_retry_tx_ctx as current_retry_tx_ctx
from pgdorm.runtime._primitives._trace import emit_trace_flush as emit_trace_flush
from pgdorm.runtime._primitives._trace import make_multi_pool_trace as make_multi_pool_trace
from pgdorm.runtime._primitives._trace import next_global_tx_id as next_global_tx_id
from pgdorm.runtime._primitives._trace import reset_active_tx_meta as reset_active_tx_meta
from pgdorm.runtime._primitives._trace import reset_retry_tx_ctx as reset_retry_tx_ctx
from pgdorm.runtime._primitives._trace import set_active_tx_meta as set_active_tx_meta
from pgdorm.runtime._primitives._trace import set_retry_tx_ctx as set_retry_tx_ctx
from pgdorm.runtime._primitives._trace import (
    trace_wants_per_stmt_timing as trace_wants_per_stmt_timing,
)
from pgdorm.runtime._primitives._wire_types import _PAUSED as _PAUSED
from pgdorm.runtime._primitives._wire_types import _STATE as _STATE
from pgdorm.runtime._primitives._wire_types import BatchFlushSummary as BatchFlushSummary
from pgdorm.runtime._primitives._wire_types import ColumnDesc as ColumnDesc
from pgdorm.runtime._primitives._wire_types import ExecutedStmtInfo as ExecutedStmtInfo
from pgdorm.runtime._primitives._wire_types import HandshakeResult as HandshakeResult
from pgdorm.runtime._primitives._wire_types import PgErrorFields as PgErrorFields
from pgdorm.runtime._primitives._wire_types import PgWireError as PgWireError
from pgdorm.runtime._primitives._wire_types import RawNotification as RawNotification
from pgdorm.runtime._primitives._wire_types import RowFactoryBuilder as RowFactoryBuilder
from pgdorm.runtime._primitives._wire_types import WireStmt as WireStmt
from pgdorm.runtime._primitives._wire_types import WireStmtResult as WireStmtResult
from pgdorm.runtime._primitives._wire_types import is_sql_cov_active as is_sql_cov_active
from pgdorm.runtime._primitives._wire_types import merge_flush_summaries as merge_flush_summaries
from pgdorm.runtime._primitives._wire_types import (
    pg_error_fields_from_diagnostic as pg_error_fields_from_diagnostic,
)
from pgdorm.runtime._primitives._wire_types import redact_dsn as redact_dsn
