"""PostgreSQL SQLSTATE exception hierarchy and wire/runtime error classes."""

from collections.abc import Sequence
from typing import Never, Protocol, runtime_checkable

from pgdorm.model import (
    Check,
    ColBase,
    Exclude,
    ForeignKey,
    PgdormError,
    Table,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    auto_ck_ident,
    auto_ex_ident,
    auto_fk_ident,
    auto_pk_ident,
    auto_temporal_ident,
    auto_uq_ident,
)
from pgdorm.runtime._primitives._wire_types import (
    PgErrorFields,
    PgWireError,
    pg_error_fields_from_diagnostic,
)


class _PgErrorProto(Protocol):
    schema_name: str | None
    table_name: str | None
    column_name: str | None
    constraint_name: str | None


def _owner_matches(err: _PgErrorProto, owner: type[Table] | None) -> bool:
    if owner is None:
        return True
    meta = owner.__pg_meta__
    if err.schema_name is not None and err.schema_name != meta.schema:
        return False
    return not (err.table_name is not None and err.table_name != meta.table)


def _col_owner(col: ColBase) -> type[Table] | None:
    owner = col.owner
    return owner if isinstance(owner, type) and issubclass(owner, Table) else None


def _resolve_col_names(cols: Sequence[object]) -> tuple[type[Table] | None, tuple[str, ...]]:
    owner: type[Table] | None = None
    names: list[str] = []
    for c in cols:
        if isinstance(c, ColBase):
            if owner is None:
                owner = _col_owner(c)
            names.append(c.name)
        elif isinstance(c, str):
            names.append(c)
    return owner, tuple(names)


def _match_column_error(err: _PgErrorProto, col: ColBase, kind: str) -> bool:
    owner = _col_owner(col)
    if not _owner_matches(err, owner):
        return False
    if kind == "not_null":
        return err.column_name == col.name
    cname = err.constraint_name
    if not cname or owner is None:
        return False
    meta = owner.__pg_meta__
    tname = meta.table
    if kind == "unique":
        candidates = {
            auto_uq_ident(tname, (col.name,)),
            auto_pk_ident(tname, (col.name,)),
            f"uq__{tname}__{col.name}",
            f"{tname}_{col.name}_key",
        }
        for uq in meta.resolved_uniques:
            if uq.columns == (col.name,) and uq.name:
                candidates.add(uq.name)
        return cname in candidates
    if kind == "fk":
        return any(fk.columns == (col.name,) and fk.name == cname for fk in meta.resolved_fks)
    return False


def _match_unique_obj(err: _PgErrorProto, target: Unique) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    owner, col_names = _resolve_col_names(target.col_refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if target.name is not None:
        return cname == target.name
    tname = owner.__pg_meta__.table
    joined = "_".join(col_names)
    return cname in {
        auto_uq_ident(tname, col_names),
        f"uq__{tname}__{joined}",
        f"{tname}_{joined}_key",
    }


def _match_check_obj(err: _PgErrorProto, target: Check) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    if target.name is not None:
        return cname == target.name
    tname = err.table_name
    if not tname:
        return False
    return cname == auto_ck_ident(tname, target.expr_sql)


def _match_temporal_unique(err: _PgErrorProto, target: TemporalUnique) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    refs = target.col_refs
    if not refs:
        return False
    owner, all_names = _resolve_col_names(refs)
    if not _owner_matches(err, owner) or owner is None:
        return False
    eq_cols, range_name = all_names[:-1], all_names[-1]
    expected = target.name or auto_temporal_ident(
        owner.__pg_meta__.table, eq_cols, range_name, is_pk=False
    )
    return cname == expected


def _match_exclude_obj(err: _PgErrorProto, target: Exclude) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    owner: type[Table] | None = None
    pairs: list[tuple[str, str]] = []
    for elem, op in target.elements:
        if isinstance(elem, ColBase):
            if owner is None:
                owner = _col_owner(elem)
            pairs.append((elem.name, str(op)))
        else:
            pairs.append((str(elem), str(op)))
    if not _owner_matches(err, owner) or owner is None:
        return False
    using_val = str(target.using)
    expected = target.name or auto_ex_ident(owner.__pg_meta__.table, using_val, pairs)
    return cname == expected


def _match_fk_obj(err: _PgErrorProto, target: ForeignKey | TemporalForeignKey) -> bool:
    cname = err.constraint_name
    if not cname:
        return False
    owner, col_names = _resolve_col_names(target.local_refs)
    ref_owner, ref_names = _resolve_col_names(target.ref_cols)
    if not _owner_matches(err, owner) or owner is None:
        return False
    if target.name:
        return cname == target.name
    meta = owner.__pg_meta__
    if ref_owner is not None:
        expected = auto_fk_ident(meta.table, col_names, ref_owner.__pg_meta__.table, ref_names)
        if cname == expected:
            return True
    return any(fk.columns == col_names and fk.name == cname for fk in meta.resolved_fks)


def match_pg_error_target(err: _PgErrorProto, target: object, *, kind: str) -> bool:
    """Match a PostgresError against a constraint name, column, or constraint descriptor."""
    matched = False
    match target:
        case str():
            matched = (
                target in (err.column_name, err.constraint_name)
                if kind == "not_null"
                else err.constraint_name == target
            )
        case ColBase():
            matched = _match_column_error(err, target, kind)
        case Unique():
            matched = _match_unique_obj(err, target)
        case Check():
            matched = _match_check_obj(err, target)
        case TemporalUnique():
            matched = _match_temporal_unique(err, target)
        case Exclude():
            matched = _match_exclude_obj(err, target)
        case ForeignKey() | TemporalForeignKey():
            matched = _match_fk_obj(err, target)
    return matched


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
        target: (
            str
            | ColBase
            | Unique
            | Check
            | TemporalUnique
            | Exclude
            | ForeignKey
            | TemporalForeignKey
            | None
        ) = None,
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


class ConnectionLostError(PgdormError):
    """Base error for lost database connections (`WireTransportError` and `AdminShutdownError`).

    Includes `OutcomeUnknownError` when a drop happened mid-COMMIT; check `OutcomeUnknownError`
    first and only retry idempotent work.
    """


class AdminShutdownError(PostgresError, ConnectionLostError):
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


class StreamInterruptedError(PgdormError, RuntimeError):
    """Raised when an active tx.stream() is closed early by another statement on the same tx."""


class TooManyRequestsError(PgdormError, RuntimeError):
    """Raised when waiters exceed PoolConfig.max_waiting."""


class WireTransportError(ConnectionLostError, RuntimeError):
    """Raised on invalid DSN, TLS handshake failure, or broken TCP/wire transport."""


class OutcomeUnknownError(WireTransportError):
    """Raised when the connection dropped mid-COMMIT and transaction outcome is unknown."""


class WireTimeoutError(WireTransportError, TimeoutError):
    """Raised when a wire operation exceeds its deadline."""


class TransactionTimeoutError(WireTimeoutError):
    """Raised when a transaction exceeds its client-side `TxOptions.timeout` deadline."""


class PoolTimeoutError(PgdormError, TimeoutError):
    """Raised when acquiring a connection from the pool exceeds acquire_timeout."""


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


_STARTUP_FATAL_PATTERNS: tuple[tuple[str, str], ...] = (
    (" does not exist", "3D000"),
    ("password authentication failed", "28P01"),
    ("authentication failed", "28000"),
    ("no pg_hba.conf entry", "28000"),
    ("requires a valid client certificate", "28000"),
    ("too many clients", "53300"),
    ("remaining connection slots", "53300"),
    ("terminating connection due to administrator command", "57P01"),
    ("terminating connection because of crash", "57P02"),
    ("database system is starting up", "57P03"),
    ("database system is shutting down", "57P03"),
    ("invalid value for parameter", "22023"),
    ("unrecognized configuration parameter", "42704"),
)


def _startup_fatal_sqlstate(msg: str) -> str | None:
    if "FATAL:" not in msg and "ERROR:" not in msg:
        return None
    low = msg.lower()
    if "role " in low and " does not exist" in low:
        return "28000"
    for needle, code in _STARTUP_FATAL_PATTERNS:
        if needle in low:
            return code
    return "08006"


def _is_tls_handshake_error(msg: str) -> bool:
    low = msg.lower()
    if "does not support ssl" in low:
        return False
    return any(tok in low for tok in ("ssl error", "certificate", "tls", "ssl syscall"))


def _translate_psycopg_error(exc: BaseException) -> BaseException:
    import psycopg  # noqa: PLC0415 — lazy driver import

    if isinstance(exc, psycopg.errors.ConnectionTimeout):
        return WireTimeoutError(str(exc))
    if isinstance(exc, psycopg.Error):
        if exc.sqlstate:
            return pg_error_from_fields(
                pg_error_fields_from_diagnostic(exc.diag, fallback_message=str(exc))
            )
        msg = str(exc)
        fatal_code = _startup_fatal_sqlstate(msg)
        if fatal_code is not None:
            return pg_error_from_fields(PgErrorFields(sqlstate=fatal_code, message=msg))
        if _is_tls_handshake_error(msg):
            return WireTransportError(f"TLS handshake failed: {msg}")
        return WireTransportError(msg)
    return exc


def translate_wire_error(exc: BaseException) -> BaseException:
    if isinstance(exc, PgWireError):
        return pg_error_from_fields(
            exc.fields,
            sql=exc.sql,
            op_tag=exc.op_tag,
            stmt_index=exc.stmt_index,
        )
    if type(exc).__module__.startswith("psycopg"):
        return _translate_psycopg_error(exc)
    if isinstance(exc, (ConnectionError, OSError)):
        return WireTransportError(str(exc))
    return exc


def outcome_unknown_on_commit(exc: BaseException) -> BaseException:
    """Translate a wire transport failure during COMMIT into OutcomeUnknownError."""
    err = translate_wire_error(exc)
    if isinstance(err, OutcomeUnknownError):
        return err
    if isinstance(err, WireTransportError):
        return OutcomeUnknownError(
            f"Connection lost mid-COMMIT before PostgreSQL replied ({err}); "
            "transaction outcome is unknown"
        )
    return err


def reraise_wire_error(exc: BaseException) -> Never:
    """Translate a wire/driver exception and raise without self-chaining `__cause__`."""
    err = translate_wire_error(exc)
    if err is not exc:
        raise err from exc
    raise exc


@runtime_checkable
class _SqlstateCarrier(Protocol):
    sqlstate: str | None


def sqlstate_of(exc: BaseException | None) -> str | None:
    """Return the 5-character PostgreSQL SQLSTATE code from a driver or runtime error, if any."""
    if isinstance(exc, PostgresError):
        return exc.sqlstate
    if isinstance(exc, _SqlstateCarrier):
        return exc.sqlstate
    return None


def reraise_commit_error(exc: BaseException) -> Never:
    """Translate a COMMIT failure (promoting wire drops to OutcomeUnknownError) safely."""
    err = outcome_unknown_on_commit(exc)
    if err is not exc:
        raise err from exc
    raise exc
