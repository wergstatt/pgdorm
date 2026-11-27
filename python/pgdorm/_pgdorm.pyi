from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from uuid import UUID

def engine_version() -> str: ...
def min_postgres_version() -> int: ...
def render_svg_erd(table_specs: Sequence[Any]) -> str: ...
def new_uuidv7() -> UUID: ...

class SubtransactionLimitError(RuntimeError): ...

class PostgresError(RuntimeError):
    sqlstate: str
    message: str
    detail: str | None
    hint: str | None
    table: str | None
    column: str | None
    constraint: str | None

class IntegrityError(PostgresError): ...
class RestrictViolationError(IntegrityError): ...
class NotNullViolationError(IntegrityError): ...
class ForeignKeyViolationError(IntegrityError): ...
class UniqueViolationError(IntegrityError): ...
class CheckViolationError(IntegrityError): ...
class ExclusionViolationError(IntegrityError): ...
class RetryablePgError(PostgresError): ...

class RustExpr:
    @staticmethod
    def column(name: str, table: str | None = None) -> RustExpr: ...
    @staticmethod
    def param(value: Any, pg_type: str) -> RustExpr: ...
    @staticmethod
    def binary(left: RustExpr, op: str, right: RustExpr) -> RustExpr: ...
    @staticmethod
    def eq_any(expr: RustExpr, values: list[Any], elem_type: str) -> RustExpr: ...
    @staticmethod
    def is_null(inner: RustExpr) -> RustExpr: ...
    @staticmethod
    def is_not_null(inner: RustExpr) -> RustExpr: ...
    @staticmethod
    def not_(inner: RustExpr) -> RustExpr: ...
    @staticmethod
    def star() -> RustExpr: ...
    @staticmethod
    def tuple_(items: list[RustExpr]) -> RustExpr: ...
    @staticmethod
    def func(
        name: str,
        args: list[RustExpr],
        distinct: bool = False,
        filter: RustExpr | None = None,
        null_treatment: str | None = None,
        partition_by: list[RustExpr] | None = None,
        order_by: list[tuple[str | None, str, bool, bool]] | None = None,
        frame: str | None = None,
    ) -> RustExpr: ...

class RustCompiledQuery:
    @property
    def sql(self) -> str: ...
    @property
    def shape_hash(self) -> int: ...
    @property
    def param_types(self) -> list[str]: ...
    @property
    def cacheable(self) -> bool: ...
    @property
    def requires_pg19(self) -> bool: ...
    @property
    def op_tag(self) -> str | None: ...
    @staticmethod
    def compile_select(
        schema: str | None,
        table: str,
        columns: list[tuple[str | None, str]],
        joins: Sequence[
            tuple[
                str,
                str | None,
                str,
                str | None,
                list[str] | None,
                list[tuple[str, str, str, str]] | None,
            ]
        ]
        | None = None,
        filter: RustExpr | None = None,
        order_by: list[tuple[str | None, str, bool, bool]] | None = None,
        limit: int | None = None,
        tag: str | None = None,
        table_alias: str | None = None,
        select_exprs: list[tuple[RustExpr, str | None]] | None = None,
        group_by: list[tuple[str, list[list[RustExpr]]]] | None = None,
        having: RustExpr | None = None,
        qualify: RustExpr | None = None,
        for_lock: tuple[str, list[str], str] | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert(
        schema: str | None,
        table: str,
        columns: list[str],
        values: list[Any],
        value_types: list[str],
        returning: Sequence[tuple[str, str]],
        on_conflict: tuple[str, list[str], str | None] | None = None,
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert_many(
        schema: str | None,
        table: str,
        columns: list[str],
        column_types: list[str],
        column_arrays: list[list[Any]],
        returning: Sequence[tuple[str, str]],
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_update(
        schema: str | None,
        table: str,
        set_columns: list[str],
        set_values: list[Any],
        set_types: list[str],
        filter: RustExpr | None = None,
        returning: Sequence[tuple[str, str]] | None = None,
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_delete(
        schema: str | None,
        table: str,
        filter: RustExpr | None = None,
        returning: Sequence[tuple[str, str]] | None = None,
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_raw(
        sql: str,
        values: list[Any],
        value_types: list[str],
        cache_prepared: bool = True,
        temp_init_key: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_temp_ddl(
        table_spec: Any,
        temp_init_key: str | None = None,
    ) -> list[RustCompiledQuery]: ...
    @staticmethod
    def compile_merge(
        target_schema: str | None,
        target_table: str,
        source_schema: str | None,
        source_table: str,
        source_is_temp: bool,
        on_pairs: list[tuple[str, str]],
        clauses: list[tuple[bool, str, list[tuple[str, str]]]],
        returning: Sequence[tuple[str, str]],
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_set_op(
        op: str,
        left: RustCompiledQuery,
        right: RustCompiledQuery,
        order_by: list[tuple[str | None, str, bool, bool]] | None = None,
        limit: int | None = None,
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_with_ctes(
        ctes: list[
            tuple[
                str,
                list[str],
                bool,
                bool | None,
                RustCompiledQuery,
                tuple[bool, RustCompiledQuery] | None,
                tuple[str, list[str], str] | None,
                tuple[list[str], str, str] | None,
            ]
        ],
        main: RustCompiledQuery,
        tag: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def format_chunked_jsonb_object(table_alias: str, fields: list[tuple[str, str]]) -> str: ...

class RustListener:
    def recv(self, timeout_ms: int | None = None) -> Awaitable[tuple[int, str, str] | None]: ...
    def listen(self, channel: str) -> Awaitable[None]: ...
    def unlisten(self, channel: str) -> Awaitable[None]: ...
    def close(self) -> Awaitable[None]: ...

class ArrowStream:
    @property
    def num_rows(self) -> int: ...
    @property
    def num_batches(self) -> int: ...
    @property
    def column_names(self) -> list[str]: ...
    def __arrow_c_stream__(self, requested_schema: Any = None) -> Any: ...

class RustTraceRecorder:
    def __init__(self) -> None: ...
    def snapshot(self) -> list[dict[str, Any]]: ...
    def clear(self) -> None: ...

class RustPool:
    @staticmethod
    def connect(
        dsn: str,
        max_size: int = 8,
        search_path: str | None = None,
        pool_mode: str = "direct",
        prepared_statements: bool = True,
    ) -> Awaitable[RustPool]: ...
    @property
    def server_version_num(self) -> int: ...
    @property
    def is_pg19(self) -> bool: ...
    @property
    def pool_mode(self) -> str: ...
    @property
    def prepared_statements(self) -> bool: ...
    def close(self) -> None: ...
    def set_observer(
        self, recorder: RustTraceRecorder | None = None
    ) -> RustTraceRecorder | None: ...
    def set_telemetry_callback(
        self, callback: Callable[[dict[str, Any]], None] | None = None
    ) -> None: ...
    def stats(self) -> dict[str, int]: ...
    def create_table(
        self,
        table_spec: Any,
        schema_override: str | None = None,
    ) -> Awaitable[list[str]]: ...
    def execute_raw(self, sql: str) -> Awaitable[None]: ...
    def execute_compiled(
        self, query: RustCompiledQuery, hydrate_cls: Any = None
    ) -> Awaitable[tuple[list[Any], int]]: ...
    def execute_json(
        self, query: RustCompiledQuery, single_object: bool = False
    ) -> Awaitable[bytes]: ...
    def execute_arrow(self, query: RustCompiledQuery) -> Awaitable[ArrowStream]: ...
    def copy_to_arrow(
        self,
        copy_sql: str,
        columns: list[tuple[str, str]],
        batch_size: int = 65536,
    ) -> Awaitable[ArrowStream]: ...
    def copy_from_arrow(
        self,
        copy_sql: str,
        col_types: list[str],
        source: Any,
        text_format: bool = False,
        requires_pg19: bool = False,
    ) -> Awaitable[int]: ...
    def execute_pipeline(
        self,
        queries: list[RustCompiledQuery],
        hydrate_classes: list[Any] | None = None,
    ) -> Awaitable[list[tuple[list[Any], int]]]: ...
    def explain_compiled(
        self,
        query: RustCompiledQuery,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
    ) -> Awaitable[str]: ...
    def query_raw(self, sql: str) -> Awaitable[tuple[list[tuple[Any, ...]], int]]: ...
    def listen(self, channels: list[str]) -> Awaitable[RustListener]: ...
    def begin(
        self,
        isolation: str | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: list[tuple[str, str]] | None = None,
        max_savepoints: int = 64,
    ) -> Awaitable[RustTx]: ...

class RustTx:
    def execute_compiled(
        self, query: RustCompiledQuery, hydrate_cls: Any = None
    ) -> Awaitable[tuple[list[Any], int]]: ...
    def execute_json(
        self, query: RustCompiledQuery, single_object: bool = False
    ) -> Awaitable[bytes]: ...
    def execute_arrow(self, query: RustCompiledQuery) -> Awaitable[ArrowStream]: ...
    def copy_to_arrow(
        self,
        copy_sql: str,
        columns: list[tuple[str, str]],
        batch_size: int = 65536,
    ) -> Awaitable[ArrowStream]: ...
    def copy_from_arrow(
        self,
        copy_sql: str,
        col_types: list[str],
        source: Any,
        text_format: bool = False,
        requires_pg19: bool = False,
    ) -> Awaitable[int]: ...
    def execute_pipeline(
        self,
        queries: list[RustCompiledQuery],
        commit: bool = False,
        hydrate_classes: list[Any] | None = None,
    ) -> Awaitable[list[tuple[list[Any], int]]]: ...
    def query_raw(self, sql: str) -> Awaitable[tuple[list[tuple[Any, ...]], int]]: ...
    def savepoint(self) -> Awaitable[str]: ...
    def release_savepoint(self, name: str) -> Awaitable[None]: ...
    def rollback_to_savepoint(self, name: str) -> Awaitable[None]: ...
    def commit(self) -> Awaitable[None]: ...
    def rollback(self) -> Awaitable[None]: ...
