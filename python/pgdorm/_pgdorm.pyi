from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from typing import ClassVar, Literal, Protocol, TypedDict
from uuid import UUID

from pgdorm.enums import (
    GroupByKind,
    IsolationLevel,
    OnCommit,
    PartitionStrategy,
    PoolMode,
    RowLockMode,
    RowLockWait,
    SetOpKind,
)

class _RangeLike(Protocol):
    @property
    def lower(self) -> int | date | datetime | None: ...
    @property
    def upper(self) -> int | date | datetime | None: ...
    @property
    def lower_inc(self) -> bool: ...
    @property
    def upper_inc(self) -> bool: ...
    @property
    def empty(self) -> bool: ...

type _JsonScalar = bool | int | float | str | None
type _JsonValue = _JsonScalar | Sequence[_JsonValue] | Mapping[str, _JsonValue]

class _ModelDumpable(Protocol):
    def model_dump(self, *, mode: str = ...) -> _JsonValue: ...

class _DataclassLike(Protocol):
    @property
    def __dataclass_fields__(self) -> Mapping[str, object]: ...

type _PgScalar = (
    bool
    | int
    | float
    | str
    | bytes
    | bytearray
    | UUID
    | date
    | time
    | datetime
    | timedelta
    | Decimal
    | IPv4Address
    | IPv6Address
    | IPv4Interface
    | IPv6Interface
    | Enum
    | _RangeLike
    | _ModelDumpable
    | _DataclassLike
    | None
)
type _PgValue = _PgScalar | Sequence[_PgValue] | Mapping[str, _PgValue]
type _SeedPk = int | UUID | Enum | str
type _InsertParam = _PgValue | tuple[str | None, str, str] | tuple[str, RustPgType]
type _UpdateParam = _PgValue | RustExpr
type _OnConflictSpec = (
    tuple[Literal["do_nothing"], list[str], None]
    | tuple[
        Literal["do_update"],
        list[str],
        tuple[list[str], list[_UpdateParam], list[RustPgType | str], RustExpr | None],
    ]
    | tuple[Literal["do_select"], list[str], str | None]
)
type _MergeSourceSpec = (
    tuple[Literal["table"], tuple[str | None, str, bool]]
    | tuple[Literal["select"], RustCompiledQuery]
    | tuple[
        Literal["unnest"],
        tuple[list[str], list[RustPgType | str], list[list[_PgValue]]],
    ]
)

class _GeneratedSpecProto(Protocol):
    @property
    def expr_sql(self) -> str: ...
    @property
    def stored(self) -> bool: ...

class _ColumnIrSpecProto(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def pg_type(self) -> str: ...
    @property
    def nullable(self) -> bool: ...
    @property
    def primary_key(self) -> bool: ...
    @property
    def unique(self) -> bool: ...
    @property
    def identity(self) -> bool: ...
    @property
    def is_discriminator(self) -> bool: ...
    @property
    def default_sql(self) -> str | None: ...
    @property
    def generated(self) -> _GeneratedSpecProto | None: ...

class _ForeignKeyIrSpecProto(Protocol):
    @property
    def name(self) -> str | None: ...
    @property
    def columns(self) -> Sequence[str]: ...
    @property
    def ref_schema(self) -> str | None: ...
    @property
    def ref_table(self) -> str: ...
    @property
    def ref_columns(self) -> Sequence[str]: ...
    @property
    def on_delete(self) -> str | None: ...
    @property
    def on_delete_columns(self) -> Sequence[str]: ...
    @property
    def auto_index(self) -> bool: ...
    @property
    def deferrable(self) -> bool: ...
    @property
    def initially_deferred(self) -> bool: ...

class _UniqueIrSpecProto(Protocol):
    @property
    def name(self) -> str | None: ...
    @property
    def columns(self) -> Sequence[str]: ...

class _IndexIrSpecProto(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def columns(self) -> Sequence[str]: ...
    @property
    def column_orders(self) -> Sequence[str]: ...
    @property
    def unique(self) -> bool: ...
    @property
    def where_sql(self) -> str | None: ...

class _TemporalIrSpecProto(Protocol):
    @property
    def name(self) -> str | None: ...
    @property
    def columns(self) -> Sequence[str]: ...
    @property
    def range_column(self) -> str: ...
    @property
    def is_primary_key(self) -> bool: ...

class _CheckIrSpecProto(Protocol):
    @property
    def name(self) -> str | None: ...
    @property
    def expr_sql(self) -> str: ...

class _PartitionByProto(Protocol):
    @property
    def strategy(self) -> PartitionStrategy: ...
    @property
    def columns(self) -> Sequence[str]: ...

class _TableIrSpecProto(Protocol):
    @property
    def schema(self) -> str | None: ...
    @property
    def name(self) -> str: ...
    @property
    def columns(self) -> Sequence[_ColumnIrSpecProto]: ...
    @property
    def pk_order(self) -> Sequence[str]: ...
    @property
    def foreign_keys(self) -> Sequence[_ForeignKeyIrSpecProto]: ...
    @property
    def unique_constraints(self) -> Sequence[_UniqueIrSpecProto]: ...
    @property
    def indexes(self) -> Sequence[_IndexIrSpecProto]: ...
    @property
    def temporal_constraints(self) -> Sequence[_TemporalIrSpecProto]: ...
    @property
    def checks(self) -> Sequence[_CheckIrSpecProto]: ...
    @property
    def preserved_constraints(self) -> Sequence[str]: ...
    @property
    def partition_by(self) -> _PartitionByProto | None: ...
    @property
    def temp_mode(self) -> OnCommit | None: ...

class _HydrateModel(Protocol):
    __pg_column_order__: ClassVar[tuple[str, ...]]

type _HydrateTarget = type[object] | None
type _HydrateRow = _HydrateModel | tuple[_PgValue, ...] | _DataclassLike | _ModelDumpable

class _ArrowStreamExportable(Protocol):
    # typing-boundary: Arrow C Stream PyCapsule protocol uses untyped PyCapsule objects
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...

class RustPoolStats:
    @property
    def max_size(self) -> int: ...
    @property
    def connections_idle(self) -> int: ...
    @property
    def connections_in_use(self) -> int: ...
    @property
    def connections_opened(self) -> int: ...
    @property
    def connections_closed(self) -> int: ...
    @property
    def queries_executed(self) -> int: ...
    @property
    def rtts_total(self) -> int: ...
    @property
    def prepared_hits(self) -> int: ...
    @property
    def prepared_misses(self) -> int: ...
    @property
    def errors_total(self) -> int: ...
    @property
    def acquire_wait_us_total(self) -> int: ...

class RustExecutedStmt:
    @property
    def sql(self) -> str: ...
    @property
    def op_tag(self) -> str | None: ...
    @property
    def shape_hash(self) -> int: ...
    @property
    def prepared_hit(self) -> bool: ...
    @property
    def rows(self) -> int: ...
    @property
    def rows_affected(self) -> int: ...

class RustWireFlush:
    @property
    def wave_index(self) -> int: ...
    @property
    def statements(self) -> list[RustExecutedStmt]: ...
    @property
    def sync_count(self) -> int: ...
    @property
    def bytes_sent(self) -> int: ...
    @property
    def bytes_recv(self) -> int: ...
    @property
    def wall_us(self) -> int: ...
    @property
    def pool_wait_us(self) -> int: ...
    @property
    def error_sqlstate(self) -> str | None: ...
    @property
    def error_message(self) -> str | None: ...

def engine_version() -> str: ...
def is_debug_build() -> bool: ...
def min_postgres_version() -> int: ...
def clamp_pg_ident(name: str) -> str: ...
def auto_pg_ident(kind: str, table: str, parts: Sequence[str]) -> str: ...
def qualify_table(schema: str | None, table: str) -> str: ...
def create_extension_ddl(name: str, schema: str) -> RustCompiledDdl: ...
def render_svg_erd(table_specs: Sequence[_TableIrSpecProto], focus: Sequence[str] = ()) -> str: ...
def new_uuidv7() -> UUID: ...

class SubtransactionLimitError(RuntimeError): ...
class TooManyRequestsError(RuntimeError): ...

class PostgresError(RuntimeError):
    sqlstate: str
    message: str
    detail: str | None
    hint: str | None
    schema: str | None
    schema_name: str | None
    table: str | None
    table_name: str | None
    column: str | None
    column_name: str | None
    constraint: str | None
    constraint_name: str | None
    position: int | None
    context: str | None
    stmt_index: int | None
    op_tag: str | None
    sql: str | None

class IntegrityError(PostgresError): ...
class RestrictViolationError(IntegrityError): ...
class NotNullViolationError(IntegrityError): ...
class ForeignKeyViolationError(IntegrityError): ...
class UniqueViolationError(IntegrityError): ...
class CheckViolationError(IntegrityError): ...
class ExclusionViolationError(IntegrityError): ...
class RetryablePgError(PostgresError): ...
class LockNotAvailableError(PostgresError): ...
class QueryCanceledError(PostgresError): ...
class InsufficientPrivilegeError(PostgresError): ...
class ReadOnlyTransactionError(PostgresError): ...
class AdminShutdownError(PostgresError): ...

class RustPgType:
    @staticmethod
    def parse(spec: str) -> RustPgType: ...
    @property
    def sql(self) -> str: ...
    @property
    def canonical(self) -> str: ...
    @property
    def oid(self) -> int: ...

class _WindowCompileSpecProto(Protocol):
    @property
    def partition_by(self) -> list[RustExpr] | None: ...
    @property
    def order_by(self) -> Sequence[_OrderBySpecProto] | None: ...
    @property
    def frame(
        self,
    ) -> tuple[str, tuple[str, int | None], tuple[str, int | None] | None] | None: ...
    @property
    def agg_order_by(self) -> Sequence[_OrderBySpecProto] | None: ...
    @property
    def within_group(self) -> Sequence[_OrderBySpecProto] | None: ...

class RustExpr:
    @staticmethod
    def column(name: str, table: str | None = None) -> RustExpr: ...
    @staticmethod
    def excluded(name: str) -> RustExpr: ...
    @staticmethod
    def table_row(qualifier: str) -> RustExpr: ...
    @staticmethod
    def param(value: _PgValue, pg_type: RustPgType | str) -> RustExpr: ...
    @staticmethod
    def param_slot(name: str, pg_type: RustPgType | str) -> RustExpr: ...
    @staticmethod
    def eq_any_slot(expr: RustExpr, name: str, elem_type: RustPgType | str) -> RustExpr: ...
    @staticmethod
    def binary(left: RustExpr, op: str, right: RustExpr) -> RustExpr: ...
    @staticmethod
    def eq_any(
        expr: RustExpr, values: Sequence[_PgValue], elem_type: RustPgType | str
    ) -> RustExpr: ...
    @staticmethod
    def ne_all(
        expr: RustExpr, values: Sequence[_PgValue], elem_type: RustPgType | str
    ) -> RustExpr: ...
    @staticmethod
    def between(
        expr: RustExpr, low: RustExpr, high: RustExpr, negated: bool = False
    ) -> RustExpr: ...
    @staticmethod
    def is_bool(expr: RustExpr, expected: bool, negated: bool = False) -> RustExpr: ...
    @staticmethod
    def case(
        whens: list[tuple[RustExpr, RustExpr]], else_expr: RustExpr | None = None
    ) -> RustExpr: ...
    @staticmethod
    def exists(subquery: RustCompiledQuery, negated: bool = False) -> RustExpr: ...
    @staticmethod
    def in_subquery(
        expr: RustExpr, subquery: RustCompiledQuery, negated: bool = False
    ) -> RustExpr: ...
    @staticmethod
    def scalar_subquery(subquery: RustCompiledQuery) -> RustExpr: ...
    @staticmethod
    def collate(expr: RustExpr, collation: str) -> RustExpr: ...
    @staticmethod
    def at_time_zone(expr: RustExpr, tz: RustExpr) -> RustExpr: ...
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
    def cast(inner: RustExpr, pg_type: RustPgType | str) -> RustExpr: ...
    @staticmethod
    def extract(field: str, source: RustExpr) -> RustExpr: ...
    @staticmethod
    def func(
        name: str,
        args: list[RustExpr],
        distinct: bool = False,
        filter: RustExpr | None = None,
        window: _WindowCompileSpecProto | None = None,
    ) -> RustExpr: ...
    def to_ddl_sql(self) -> str: ...

class _CreateTableDdlSpecProto(Protocol):
    @property
    def schema(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def columns(self) -> list[tuple[str, str, bool, bool, str | None, str | None, bool]]: ...
    @property
    def pk_columns(self) -> list[str]: ...
    @property
    def uniques(self) -> list[tuple[str, list[str]]]: ...
    @property
    def temporals(self) -> list[tuple[str, list[str], str, bool]]: ...
    @property
    def fks(
        self,
    ) -> list[tuple[str, list[str], str | None, str, list[str], str | None, bool, bool]]: ...
    @property
    def checks(self) -> list[tuple[str, str]]: ...
    @property
    def partition_by(self) -> tuple[str, list[str]] | None: ...

class RustCompiledDdl:
    @property
    def sql(self) -> str: ...
    @staticmethod
    def create_table_from_ir(
        table_spec: _TableIrSpecProto, default_schema: str | None = None
    ) -> list[RustCompiledDdl]: ...
    @staticmethod
    def create_schema(schema: str, if_not_exists: bool = True) -> RustCompiledDdl: ...
    @staticmethod
    def drop_schema(
        schema: str, if_exists: bool = True, cascade: bool = False
    ) -> RustCompiledDdl: ...
    @staticmethod
    def create_table(spec: _CreateTableDdlSpecProto) -> RustCompiledDdl: ...
    @staticmethod
    def create_partition(
        schema: str | None,
        parent: str,
        name: str,
        for_values: str | None = None,
        is_default: bool = False,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def drop_table(schema: str, table: str, cascade: bool = False) -> RustCompiledDdl: ...
    @staticmethod
    def rename_table(schema: str, old_name: str, new_name: str) -> RustCompiledDdl: ...
    @staticmethod
    def add_column(
        schema: str,
        table: str,
        column: tuple[str, str, bool, bool, str | None, str | None, bool],
    ) -> RustCompiledDdl: ...
    @staticmethod
    def drop_column(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def rename_column(schema: str, table: str, old_name: str, new_name: str) -> RustCompiledDdl: ...
    @staticmethod
    def alter_column_type(
        schema: str,
        table: str,
        column: str,
        new_type: str,
        using_sql: str | None = None,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def create_temp_scratch(
        name: str,
        columns: list[tuple[str, str, bool, bool, str | None, str | None, bool]],
        checks: list[tuple[str, str]],
    ) -> RustCompiledDdl: ...
    @staticmethod
    def alter_column_expression(
        schema: str, table: str, column: str, expr_sql: str
    ) -> RustCompiledDdl: ...
    @staticmethod
    def add_column_identity(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def drop_column_identity(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def add_temporal_constraint(
        schema: str,
        table: str,
        name: str,
        columns: list[str],
        range_column: str,
        is_primary_key: bool,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def set_column_default(
        schema: str, table: str, column: str, default_sql: str
    ) -> RustCompiledDdl: ...
    @staticmethod
    def drop_column_default(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def add_not_null_not_valid(
        schema: str, table: str, column: str, constraint_name: str
    ) -> RustCompiledDdl: ...
    @staticmethod
    def set_not_null(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def drop_not_null(schema: str, table: str, column: str) -> RustCompiledDdl: ...
    @staticmethod
    def add_foreign_key(
        schema: str,
        table: str,
        fk: tuple[str, list[str], str | None, str, list[str], str | None, bool, bool],
        not_valid: bool = False,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def add_check(
        schema: str,
        table: str,
        name: str,
        expr_sql: str,
        not_valid: bool = False,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def add_unique(schema: str, table: str, name: str, columns: list[str]) -> RustCompiledDdl: ...
    @staticmethod
    def add_unique_using_index(
        schema: str, table: str, name: str, index_name: str
    ) -> RustCompiledDdl: ...
    @staticmethod
    def add_primary_key(
        schema: str, table: str, name: str, columns: list[str]
    ) -> RustCompiledDdl: ...
    @staticmethod
    def restart_identity(
        schema: str, table: str, column: str, start_with: int
    ) -> RustCompiledDdl: ...
    @staticmethod
    def drop_constraint(schema: str, table: str, name: str) -> RustCompiledDdl: ...
    @staticmethod
    def validate_constraint(schema: str, table: str, name: str) -> RustCompiledDdl: ...
    @staticmethod
    def create_index(
        schema: str,
        table: str,
        name: str,
        columns: list[str],
        unique: bool = False,
        concurrently: bool = False,
        where_sql: str | None = None,
        column_orders: list[str] | None = None,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def drop_index(schema: str, name: str, concurrently: bool = False) -> RustCompiledDdl: ...
    @staticmethod
    def analyze_table(schema: str, table: str) -> RustCompiledDdl: ...
    @staticmethod
    def enable_rls(schema: str, table: str, force: bool = False) -> RustCompiledDdl: ...
    @staticmethod
    def create_policy(
        schema: str,
        table: str,
        name: str,
        using_sql: str,
        with_check_sql: str | None = None,
    ) -> RustCompiledDdl: ...
    @staticmethod
    def grant_schema(schema: str, role: str, scope: str) -> RustCompiledDdl: ...
    @staticmethod
    def create_sequence(
        schema: str, name: str, data_type: str = "bigint", if_not_exists: bool = True
    ) -> RustCompiledDdl: ...
    @staticmethod
    def alter_sequence_owned_by(
        schema: str, name: str, table_schema: str, table: str, column: str
    ) -> RustCompiledDdl: ...
    @staticmethod
    def deallocate_all() -> RustCompiledDdl: ...

class _OrderBySpecProto(Protocol):
    @property
    def table(self) -> str | None: ...
    @property
    def column(self) -> str: ...
    @property
    def descending(self) -> bool: ...
    @property
    def nulls_first(self) -> bool: ...
    @property
    def nulls_last(self) -> bool: ...
    @property
    def expr(self) -> RustExpr | None: ...

class _GroupBySpecProto(Protocol):
    @property
    def kind(self) -> GroupByKind: ...
    @property
    def sets(self) -> Sequence[Sequence[RustExpr]]: ...

class _RowLockSpecProto(Protocol):
    @property
    def mode(self) -> RowLockMode: ...
    @property
    def of_tables(self) -> Sequence[str]: ...
    @property
    def wait(self) -> RowLockWait: ...

class _ReturningSpecProto(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def column(self) -> str: ...

type _FromTableSpec = tuple[str | None, str, str | None, bool]

type _JoinWireSpec = tuple[
    str,
    str | None,
    str,
    str | None,
    list[str] | None,
    list[tuple[str, str, str, str]] | None,
    RustExpr | None,
]

class _RichJoinSpec(TypedDict, total=False):
    kind: str
    schema: str | None
    table: str
    alias: str | None
    using_cols: list[str] | None
    on_pairs: list[tuple[str, str, str, str]] | None
    on_expr: RustExpr | None
    extra_filter: RustExpr | None
    lateral_subquery: RustCompiledQuery | None

class _SelectCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    columns: list[tuple[str | None, str]]
    joins: Sequence[_JoinWireSpec | _RichJoinSpec] | None
    filter: RustExpr | None
    order_by: Sequence[_OrderBySpecProto] | None
    limit: int | None
    tag: str | None
    table_alias: str | None
    select_exprs: list[tuple[RustExpr, str | None]] | None
    group_by: Sequence[_GroupBySpecProto] | None
    having: RustExpr | None
    qualify: RustExpr | None
    for_lock: _RowLockSpecProto | None
    is_cte_ref: bool
    distinct: Sequence[RustExpr] | None

class _InsertCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    columns: list[str]
    values: Sequence[_InsertParam]
    value_types: Sequence[RustPgType | str]
    returning: Sequence[_ReturningSpecProto]
    on_conflict: _OnConflictSpec | None
    tag: str | None

class _InsertManyCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    columns: list[str]
    column_types: Sequence[RustPgType | str]
    column_arrays: Sequence[Sequence[_PgValue]]
    returning: Sequence[_ReturningSpecProto]
    tag: str | None
    column_defaults: list[tuple[list[bool], str | None] | None] | None
    on_conflict: _OnConflictSpec | None

class _InsertFromSelectCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    columns: list[str]
    source: RustCompiledQuery
    returning: Sequence[_ReturningSpecProto]
    on_conflict: _OnConflictSpec | None
    tag: str | None

class _UpdateCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    set_columns: list[str]
    set_values: Sequence[_UpdateParam]
    set_types: Sequence[RustPgType | str]
    from_tables: Sequence[_FromTableSpec] | None
    filter: RustExpr | None
    returning: Sequence[_ReturningSpecProto] | None
    tag: str | None

class _MergeCompileSpec(TypedDict, total=False):
    target_schema: str | None
    target_table: str
    source: _MergeSourceSpec
    on_pairs: list[tuple[str, str]]
    clauses: list[tuple[bool, str, list[tuple[str, str]]]]
    returning: Sequence[_ReturningSpecProto]
    target_filter: RustExpr | None
    tag: str | None

class _LateralJsonbCompileSpec(TypedDict, total=False):
    parent_schema: str | None
    parent_table: str
    parent_cols: list[str]
    parent_key: str
    child_schema: str | None
    child_table: str
    child_fk: str
    json_fields: list[tuple[str, str]]
    alias: str
    child_order_by: Sequence[_OrderBySpecProto] | None
    parent_filter: RustExpr | None
    child_filter: RustExpr | None
    order_by: Sequence[_OrderBySpecProto] | None
    limit: int | None
    tag: str | None

class _CtiInsertCompileSpec(TypedDict, total=False):
    root_schema: str | None
    root_table: str
    root_cols: list[str]
    root_values: Sequence[_InsertParam]
    root_types: Sequence[RustPgType | str]
    root_returning_cols: list[str]
    steps: list[
        tuple[
            str | None,
            str,
            str,
            str | None,
            list[tuple[str, _PgValue, RustPgType | str]],
            list[str],
        ]
    ]
    returning: list[tuple[str, str]]
    tag: str | None

class _InsertSubtypeCompileSpec(TypedDict, total=False):
    schema: str | None
    table: str
    pk_name: str
    columns: list[str]
    values: Sequence[_PgValue]
    value_types: Sequence[RustPgType | str]
    sub_returning_cols: list[str]
    ancestors: list[tuple[str | None, str]]
    hydrate_table: bool
    returning: list[tuple[str, str]]
    tag: str | None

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
    def with_result_formats(self, formats: list[int]) -> RustCompiledQuery: ...
    def with_statement_timeout(self, timeout_ms: int) -> RustCompiledQuery: ...
    def wrap_server_json(self, single_object: bool) -> RustCompiledQuery: ...
    @property
    def param_slot_names(self) -> list[str]: ...
    def bind_slots(self, bound: Mapping[str, _PgValue]) -> RustCompiledQuery: ...
    @property
    def op_tag(self) -> str | None: ...
    @staticmethod
    def compile_select(spec: _SelectCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert(spec: _InsertCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert_many(spec: _InsertManyCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert_from_select(spec: _InsertFromSelectCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_update(spec: _UpdateCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_delete(
        schema: str | None,
        table: str,
        filter: RustExpr | None = None,
        returning: Sequence[_ReturningSpecProto] | None = None,
        tag: str | None = None,
        using_tables: Sequence[_FromTableSpec] | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_type_table_seed(
        schema: str | None,
        table: str,
        pk_column: str,
        pk_pg_type: RustPgType | str,
        seeds: Sequence[tuple[_SeedPk, str]],
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_temp_index(
        table: str,
        name: str,
        columns: list[str],
        temp_init_key: str | None = None,
    ) -> RustCompiledQuery: ...
    @staticmethod
    def compile_temp_analyze(table: str) -> RustCompiledQuery: ...
    @staticmethod
    def compile_temp_ddl(
        table_spec: _TableIrSpecProto,
        temp_init_key: str | None = None,
    ) -> list[RustCompiledQuery]: ...
    @staticmethod
    def compile_merge(spec: _MergeCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_set_op(
        op: SetOpKind,
        left: RustCompiledQuery,
        right: RustCompiledQuery,
        order_by: Sequence[_OrderBySpecProto] | None = None,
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
    def compile_lateral_jsonb(spec: _LateralJsonbCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_cti_insert(spec: _CtiInsertCompileSpec) -> RustCompiledQuery: ...
    @staticmethod
    def compile_insert_subtype(spec: _InsertSubtypeCompileSpec) -> RustCompiledQuery: ...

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
    # typing-boundary: Arrow C Stream PyCapsule protocol uses untyped PyCapsule objects
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...

class RustTraceRecorder:
    def __init__(self) -> None: ...
    def snapshot(self) -> list[RustWireFlush]: ...
    def clear(self) -> None: ...

class RustRowStream:
    def next_batch(self) -> Awaitable[list[_HydrateRow] | None]: ...
    def close(self) -> Awaitable[None]: ...

class RustSession:
    def execute_compiled(
        self, query: RustCompiledQuery, hydrate_cls: _HydrateTarget = None
    ) -> Awaitable[tuple[list[_HydrateRow], int]]: ...
    def open_stream(
        self,
        query: RustCompiledQuery,
        batch_size: int = 1000,
        hydrate_cls: _HydrateTarget = None,
    ) -> Awaitable[RustRowStream]: ...

class _ConnectSpecProto(Protocol):
    @property
    def dsn(self) -> str: ...
    @property
    def max_size(self) -> int: ...
    @property
    def search_path(self) -> str | Sequence[str] | None: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def prepared_statements(self) -> bool: ...
    @property
    def prepare_threshold(self) -> int: ...
    @property
    def acquire_timeout(self) -> float | None: ...
    @property
    def max_waiting(self) -> int | None: ...
    @property
    def max_queries(self) -> int | None: ...
    @property
    def max_lifetime(self) -> float | None: ...
    @property
    def idle_timeout(self) -> float | None: ...
    @property
    def test_before_acquire(self) -> bool: ...
    @property
    def application_name(self) -> str | None: ...
    @property
    def after_connect(self) -> Callable[[RustSession], Awaitable[None]] | None: ...
    @property
    def password(self) -> str | Callable[[], str | Awaitable[str]] | None: ...

class RustPool:
    @staticmethod
    def connect(opts: _ConnectSpecProto) -> Awaitable[RustPool]: ...
    @property
    def server_version(self) -> str: ...
    @property
    def server_version_num(self) -> int: ...
    @property
    def is_pg19(self) -> bool: ...
    @property
    def tls_active(self) -> bool: ...
    @property
    def channel_binding(self) -> bool: ...
    @property
    def pool_mode(self) -> str: ...
    @property
    def prepared_statements(self) -> bool: ...
    def drain(self) -> None: ...
    def close(self) -> None: ...
    def set_observer(
        self, recorder: RustTraceRecorder | None = None
    ) -> RustTraceRecorder | None: ...
    def set_telemetry_callback(
        self, callback: Callable[[RustWireFlush], None] | None = None
    ) -> None: ...
    def stats(self) -> RustPoolStats: ...
    def execute_ddl(self, ddl: RustCompiledDdl) -> Awaitable[None]: ...
    def _debug_leave_conn_in_tx(self) -> Awaitable[None]: ...
    def execute_compiled(
        self, query: RustCompiledQuery, hydrate_cls: _HydrateTarget = None
    ) -> Awaitable[tuple[list[_HydrateRow], int]]: ...
    def open_stream(
        self,
        query: RustCompiledQuery,
        batch_size: int = 1000,
        hydrate_cls: _HydrateTarget = None,
    ) -> Awaitable[RustRowStream]: ...
    def execute_json(
        self, query: RustCompiledQuery, single_object: bool = False, server_mode: bool = False
    ) -> Awaitable[bytes]: ...
    def execute_arrow(self, query: RustCompiledQuery) -> Awaitable[ArrowStream]: ...
    def copy_to_arrow(
        self,
        copy_sql: str,
        columns: Sequence[tuple[str, RustPgType | str]],
        batch_size: int = 65536,
    ) -> Awaitable[ArrowStream]: ...
    def copy_from_arrow(
        self,
        copy_sql: str,
        col_types: Sequence[RustPgType | str],
        source: _ArrowStreamExportable,
        text_format: bool = False,
        requires_pg19: bool = False,
    ) -> Awaitable[int]: ...
    def execute_pipeline(
        self,
        queries: list[RustCompiledQuery],
        hydrate_classes: Sequence[_HydrateTarget] | None = None,
    ) -> Awaitable[list[tuple[list[_HydrateRow], int]]]: ...
    def explain_compiled(
        self,
        query: RustCompiledQuery,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
    ) -> Awaitable[str]: ...
    def listen(self, channels: list[str]) -> Awaitable[RustListener]: ...
    def begin(
        self,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: list[tuple[str, str]] | None = None,
        max_savepoints: int = 64,
    ) -> Awaitable[RustTx]: ...

class RustTx:
    def execute_compiled(
        self, query: RustCompiledQuery, hydrate_cls: _HydrateTarget = None
    ) -> Awaitable[tuple[list[_HydrateRow], int]]: ...
    def open_stream(
        self,
        query: RustCompiledQuery,
        batch_size: int = 1000,
        hydrate_cls: _HydrateTarget = None,
    ) -> Awaitable[RustRowStream]: ...
    def execute_json(
        self, query: RustCompiledQuery, single_object: bool = False, server_mode: bool = False
    ) -> Awaitable[bytes]: ...
    def execute_arrow(self, query: RustCompiledQuery) -> Awaitable[ArrowStream]: ...
    def copy_to_arrow(
        self,
        copy_sql: str,
        columns: Sequence[tuple[str, RustPgType | str]],
        batch_size: int = 65536,
    ) -> Awaitable[ArrowStream]: ...
    def copy_from_arrow(
        self,
        copy_sql: str,
        col_types: Sequence[RustPgType | str],
        source: _ArrowStreamExportable,
        text_format: bool = False,
        requires_pg19: bool = False,
    ) -> Awaitable[int]: ...
    def execute_pipeline(
        self,
        queries: list[RustCompiledQuery],
        commit: bool = False,
        hydrate_classes: Sequence[_HydrateTarget] | None = None,
    ) -> Awaitable[list[tuple[list[_HydrateRow], int]]]: ...
    def execute_ddl(self, ddl: RustCompiledDdl) -> Awaitable[None]: ...
    def savepoint(self) -> Awaitable[str]: ...
    def release_savepoint(self, name: str) -> Awaitable[None]: ...
    def rollback_to_savepoint(self, name: str) -> Awaitable[None]: ...
    def commit(self) -> Awaitable[None]: ...
    def rollback(self) -> Awaitable[None]: ...
