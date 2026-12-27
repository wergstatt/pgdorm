"""PostgreSQL SQLSTATE exception hierarchy and wire/runtime error classes."""

from collections.abc import Sequence

from pgdorm.model import PgdormError
from pgdorm.runtime._primitives._auth import _AuthPgError, _AuthTransportError
from pgdorm.runtime._primitives._error_match import match_pg_error_target
from pgdorm.runtime._primitives._wire import PgWireError
from pgdorm.runtime._primitives._wire_types import PgErrorFields


class PostgresError(PgdormError, RuntimeError):
    """Base exception for PostgreSQL server errors carrying structured SQLSTATE metadata."""

    sqlstate: str
    message: str
    severity: str | None
    detail: str | None
    hint: str | None
    position: int | None
    schema_name: str | None
    table_name: str | None
    column_name: str | None
    data_type_name: str | None
    constraint_name: str | None
    routine: str | None
    sql: str | None
    op_tag: str | None
    stmt_index: int | None

    def __init__(
        self,
        message: str = "",
        *,
        fields: PgErrorFields | None = None,
        sql: str | None = None,
        op_tag: str | None = None,
        stmt_index: int | None = None,
    ) -> None:
        self.sqlstate = fields.sqlstate if fields is not None else ""
        self.message = fields.message if fields is not None and fields.message else message
        self.severity = fields.severity if fields is not None else None
        self.detail = fields.detail if fields is not None else None
        self.hint = fields.hint if fields is not None else None
        self.position = fields.position if fields is not None else None
        self.schema_name = fields.schema_name if fields is not None else None
        self.table_name = fields.table_name if fields is not None else None
        self.column_name = fields.column_name if fields is not None else None
        self.data_type_name = fields.data_type_name if fields is not None else None
        self.constraint_name = fields.constraint_name if fields is not None else None
        self.routine = fields.routine if fields is not None else None
        self.sql = sql
        self.op_tag = op_tag
        self.stmt_index = stmt_index
        super().__init__(self._format_display(message))

    def _format_display(self, fallback: str) -> str:
        if not self.sqlstate and not self.op_tag and self.stmt_index is None:
            return fallback or self.message
        parts: list[str] = []
        if self.sqlstate:
            parts.append(f"[{self.sqlstate}]")
        parts.append(self.message or fallback)
        if self.op_tag:
            parts.append(f"[op:{self.op_tag}]")
        if self.stmt_index is not None:
            parts.append(f"(stmt #{self.stmt_index})")
        return " ".join(parts)

    _match_kind: str = "generic"

    def matches(
        self,
        target: object = None,
        *,
        sqlstate: str | None = None,
        constraint: str | None = None,
        table: str | None = None,
        column: str | None = None,
        schema: str | None = None,
    ) -> bool:
        if target is not None:
            return match_pg_error_target(self, target, kind=self._match_kind)
        checks = (
            sqlstate is None or self.sqlstate == sqlstate,
            constraint is None or self.constraint_name == constraint,
            table is None or self.table_name == table,
            column is None or self.column_name == column,
            schema is None or self.schema_name == schema,
        )
        return all(checks)

    def __reduce__(self) -> tuple[object, ...]:
        if not self.sqlstate and self.sql is None and self.op_tag is None:
            return (type(self), (self.message,))
        fields = PgErrorFields(
            sqlstate=self.sqlstate,
            message=self.message,
            severity=self.severity,
            detail=self.detail,
            hint=self.hint,
            position=self.position,
            schema_name=self.schema_name,
            table_name=self.table_name,
            column_name=self.column_name,
            data_type_name=self.data_type_name,
            constraint_name=self.constraint_name,
            routine=self.routine,
        )
        return (
            _rebuild_pg_error,
            (type(self), self.message, fields, self.sql, self.op_tag, self.stmt_index),
        )


def _rebuild_pg_error(
    cls: type[PostgresError],
    message: str,
    fields: PgErrorFields,
    sql: str | None,
    op_tag: str | None,
    stmt_index: int | None,
) -> PostgresError:
    return cls(message, fields=fields, sql=sql, op_tag=op_tag, stmt_index=stmt_index)


class IntegrityError(PostgresError):
    """Class 23 — Integrity Constraint Violation."""


class UniqueViolationError(IntegrityError):
    """SQLSTATE 23505 — unique_violation."""

    _match_kind: str = "unique"


class ForeignKeyViolationError(IntegrityError):
    """SQLSTATE 23503 — foreign_key_violation."""

    _match_kind: str = "fk"


class NotNullViolationError(IntegrityError):
    """SQLSTATE 23502 — not_null_violation."""

    _match_kind: str = "not_null"


class CheckViolationError(IntegrityError):
    """SQLSTATE 23514 — check_violation."""

    _match_kind: str = "check"


class ExclusionViolationError(IntegrityError):
    """SQLSTATE 23P01 — exclusion_violation."""

    _match_kind: str = "exclude"


class RestrictViolationError(IntegrityError):
    """SQLSTATE 23001 — restrict_violation."""

    _match_kind: str = "restrict"


class RetryablePgError(PostgresError):
    """Transient serialization/deadlock errors safe to replay from transaction start."""


class DatumVersionMismatchError(RetryablePgError):
    """SQLSTATE 22P07 — datum_version_mismatch."""


class SerializationFailureError(RetryablePgError):
    """SQLSTATE 40001 — serialization_failure."""


class DeadlockDetectedError(RetryablePgError):
    """SQLSTATE 40P01 — deadlock_detected."""


class AdminShutdownError(PostgresError):
    """SQLSTATE 57P01/57P02/57P03 — admin_shutdown / crash_shutdown / cannot_connect_now."""


class ReadOnlyTransactionError(PostgresError):
    """SQLSTATE 25006 — read_only_sql_transaction."""


class InFailedSqlTransactionError(PostgresError):
    """SQLSTATE 25P02 — in_failed_sql_transaction."""


class LockNotAvailableError(PostgresError):
    """SQLSTATE 55P03 — lock_not_available."""


class QueryCanceledError(PostgresError):
    """SQLSTATE 57014 — query_canceled."""


class InsufficientPrivilegeError(PostgresError):
    """SQLSTATE 42501 — insufficient_privilege."""


class UndefinedTableError(PostgresError):
    """SQLSTATE 42P01 — undefined_table."""


class UndefinedColumnError(PostgresError):
    """SQLSTATE 42703 — undefined_column."""


class SubtransactionLimitError(PgdormError, RuntimeError):
    """Raised when nested savepoints exceed TxOptions.max_savepoints."""


class TooManyRequestsError(PgdormError, RuntimeError):
    """Raised when waiters exceed PoolConfig.max_waiting."""


class OutcomeUnknownError(PgdormError, RuntimeError):
    """Raised when the connection dropped mid-COMMIT and transaction outcome is unknown."""


class WireTimeoutError(PgdormError, TimeoutError):
    """Raised when a wire operation exceeds its deadline."""


class PoolTimeoutError(PgdormError, TimeoutError):
    """Raised when acquiring a connection from the pool exceeds acquire_timeout."""


class WireTransportError(PgdormError, RuntimeError):
    """Raised on invalid DSN, TLS handshake failure, or broken TCP/wire transport."""


class OnCommitError(ExceptionGroup[Exception], PgdormError):
    """ExceptionGroup aggregating failures raised by post-commit `tx.on_commit(...)` hooks."""

    def derive(self, excs: Sequence[Exception]) -> OnCommitError:
        return OnCommitError(self.message, list(excs))


_SQLSTATE_CLASSES: dict[str, type[PostgresError]] = {
    "22P07": DatumVersionMismatchError,
    "23001": RestrictViolationError,
    "23502": NotNullViolationError,
    "23503": ForeignKeyViolationError,
    "23505": UniqueViolationError,
    "23514": CheckViolationError,
    "23P01": ExclusionViolationError,
    "25006": ReadOnlyTransactionError,
    "25P02": InFailedSqlTransactionError,
    "40001": SerializationFailureError,
    "40P01": DeadlockDetectedError,
    "42501": InsufficientPrivilegeError,
    "42703": UndefinedColumnError,
    "42P01": UndefinedTableError,
    "55P03": LockNotAvailableError,
    "57014": QueryCanceledError,
    "57P01": AdminShutdownError,
    "57P02": AdminShutdownError,
    "57P03": AdminShutdownError,
}


def pg_error_from_fields(
    fields: PgErrorFields,
    *,
    sql: str | None = None,
    op_tag: str | None = None,
    stmt_index: int | None = None,
) -> PostgresError:
    cls = _SQLSTATE_CLASSES.get(fields.sqlstate)
    if cls is None and fields.sqlstate.startswith("23"):
        cls = IntegrityError
    if cls is None:
        cls = PostgresError
    return cls(
        fields.message,
        fields=fields,
        sql=sql,
        op_tag=op_tag,
        stmt_index=stmt_index,
    )


def translate_wire_error(exc: BaseException) -> BaseException:
    if isinstance(exc, PgWireError):
        return pg_error_from_fields(
            exc.fields,
            sql=exc.sql,
            op_tag=exc.op_tag,
            stmt_index=exc.stmt_index,
        )
    if isinstance(exc, _AuthPgError):
        return pg_error_from_fields(exc.fields)
    if isinstance(exc, _AuthTransportError):
        return WireTransportError(str(exc))
    if isinstance(exc, (ConnectionError, OSError)):
        return WireTransportError(str(exc))
    return exc
