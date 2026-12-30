"""PostgreSQL runtime wire structs, Diagnostic error extractor, and DSN redactor."""

import re
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse, urlunparse


class _CovGlobalState:
    __slots__ = ("active", "session")

    def __init__(self) -> None:
        self.active: int = 0
        self.session: object | None = None


_STATE = _CovGlobalState()
_PAUSED: ContextVar[int] = ContextVar("_pgdorm_sql_cov_paused", default=0)


def is_sql_cov_active() -> bool:
    return _STATE.active > 0 and _PAUSED.get() <= 0


class _DiagnosticProto(Protocol):
    @property
    def sqlstate(self) -> str | None: ...
    @property
    def message_primary(self) -> str | None: ...
    @property
    def severity_nonlocalized(self) -> str | None: ...
    @property
    def severity(self) -> str | None: ...
    @property
    def message_detail(self) -> str | None: ...
    @property
    def message_hint(self) -> str | None: ...
    @property
    def statement_position(self) -> str | None: ...
    @property
    def schema_name(self) -> str | None: ...
    @property
    def table_name(self) -> str | None: ...
    @property
    def column_name(self) -> str | None: ...
    @property
    def datatype_name(self) -> str | None: ...
    @property
    def constraint_name(self) -> str | None: ...
    @property
    def source_function(self) -> str | None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class PgErrorFields:
    sqlstate: str = ""
    message: str = ""
    severity: str | None = None
    detail: str | None = None
    hint: str | None = None
    position: int | None = None
    schema_name: str | None = None
    table_name: str | None = None
    column_name: str | None = None
    data_type_name: str | None = None
    constraint_name: str | None = None
    routine: str | None = None


def pg_error_fields_from_diagnostic(
    diag: _DiagnosticProto, *, fallback_message: str = ""
) -> PgErrorFields:
    raw_pos = diag.statement_position
    return PgErrorFields(
        sqlstate=diag.sqlstate or "",
        message=diag.message_primary or fallback_message,
        severity=diag.severity_nonlocalized or diag.severity,
        detail=diag.message_detail,
        hint=diag.message_hint,
        position=int(raw_pos) if raw_pos is not None and raw_pos.isdigit() else None,
        schema_name=diag.schema_name,
        table_name=diag.table_name,
        column_name=diag.column_name,
        data_type_name=diag.datatype_name,
        constraint_name=diag.constraint_name,
        routine=diag.source_function,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDesc:
    name: str
    type_oid: int
    format_code: int = 1


type RowFactoryBuilder = Callable[[tuple[ColumnDesc, ...]], Callable[[Sequence[object]], object]]


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class WireStmt:
    sql: str
    params: tuple[object, ...] = ()
    param_oids: tuple[int, ...] = ()
    param_types: tuple[str, ...] = ()
    custom_types: tuple[str, ...] = ()
    str_cols: tuple[int, ...] = ()
    result_binary: bool = True
    result_formats: tuple[int, ...] = ()
    op_tag: str | None = None
    shape_hash: int | None = None
    cacheable: bool = True
    silent: bool = False
    internal: bool = False
    requires_pg19: bool = False
    raw_json: bool = False
    client_json: bool = False
    row_factory_builder: RowFactoryBuilder | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class WireStmtResult:
    columns: tuple[ColumnDesc, ...]
    rows: list[object]
    rows_affected: int
    command_tag: str
    prepared_hit: bool
    sql: str
    op_tag: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExecutedStmtInfo:
    sql: str
    op_tag: str | None = None
    shape_hash: int = 0
    prepared_hit: bool = False
    rows: int = 0
    rows_affected: int = 0
    wall_us: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class BatchFlushSummary:
    sync_count: int
    wall_us: int
    statements: tuple[ExecutedStmtInfo, ...]
    error_sqlstate: str | None = None
    error_message: str | None = None


class PgWireError(RuntimeError):
    """Structured error raised by PgConnection carrying PG error fields and statement context."""

    def __init__(
        self,
        fields: PgErrorFields,
        *,
        stmt_index: int | None = None,
        sql: str | None = None,
        op_tag: str | None = None,
    ) -> None:
        super().__init__(fields.message)
        self.fields = fields
        self.stmt_index = stmt_index
        self.sql = sql
        self.op_tag = op_tag


@dataclass(frozen=True, kw_only=True, slots=True)
class RawNotification:
    pid: int
    channel: str
    payload: str
    reconnected: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class HandshakeResult:
    server_version: str
    server_version_num: int
    backend_pid: int
    tls_active: bool
    channel_binding: bool


class _ColumnMetaProto(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def type_code(self) -> int: ...


class _PgResultProto(Protocol):
    @property
    def ntuples(self) -> int: ...
    @property
    def nfields(self) -> int: ...
    @property
    def status(self) -> int: ...

    def fformat(self, column: int, /) -> int: ...
    def get_value(self, row: int, column: int, /) -> bytes | None: ...


class _DescCursorProto(Protocol):
    @property
    def description(self) -> Sequence[_ColumnMetaProto] | None: ...
    @property
    def pgresult(self) -> _PgResultProto | None: ...


class _PsyErrorProto(Protocol):
    @property
    def sqlstate(self) -> str | None: ...
    @property
    def diag(self) -> _DiagnosticProto: ...


def build_stmt_wire_error(
    stmts: list[WireStmt],
    err_idx: int,
    exc: _PsyErrorProto,
    *,
    stmt_offset: int,
    report_stmt_index: bool = False,
) -> PgWireError:
    fields = pg_error_fields_from_diagnostic(exc.diag, fallback_message=str(exc))
    clamped = err_idx if err_idx < len(stmts) else max(0, len(stmts) - 1)
    err_stmt = stmts[clamped]
    if not report_stmt_index or err_stmt.silent or err_stmt.internal:
        adj_idx: int | None = None
    else:
        user_pos = sum(1 for s in stmts[:clamped] if not s.silent and not s.internal)
        adj_idx = max(0, user_pos - stmt_offset)
    return PgWireError(fields, stmt_index=adj_idx, sql=err_stmt.sql, op_tag=err_stmt.op_tag)


def build_exec_infos(
    stmts: list[WireStmt],
    hits: list[bool],
    results: list[WireStmtResult],
    *,
    stmt_wall_us: Sequence[int | None] | None = None,
) -> tuple[ExecutedStmtInfo, ...]:
    return tuple(
        ExecutedStmtInfo(
            sql=s.sql,
            op_tag=s.op_tag,
            shape_hash=s.shape_hash or 0,
            prepared_hit=hits[i] if i < len(hits) else False,
            rows=len(results[i].rows) if i < len(results) else 0,
            rows_affected=results[i].rows_affected if i < len(results) else 0,
            wall_us=stmt_wall_us[i]
            if (stmt_wall_us is not None and i < len(stmt_wall_us))
            else None,
        )
        for i, s in enumerate(stmts)
        if not s.silent
    )


def emit_flush(
    on_flush: Callable[[BatchFlushSummary], None],
    statements: tuple[ExecutedStmtInfo, ...],
    wall_us: int,
    err_info: PgWireError | None,
) -> None:
    on_flush(
        BatchFlushSummary(
            sync_count=1,
            wall_us=wall_us,
            statements=statements,
            error_sqlstate=err_info.fields.sqlstate if err_info is not None else None,
            error_message=err_info.fields.message if err_info is not None else None,
        )
    )


def extract_cursor_columns(cur: _DescCursorProto) -> tuple[ColumnDesc, ...]:
    desc = cur.description
    if not desc:
        return ()
    pgres = cur.pgresult
    return tuple(
        ColumnDesc(
            name=str(col.name),
            type_oid=int(col.type_code),
            format_code=int(pgres.fformat(idx)) if pgres is not None else 1,
        )
        for idx, col in enumerate(desc)
    )


def make_psycopg_row_factory(
    builder: RowFactoryBuilder,
    cols: tuple[ColumnDesc, ...] | None = None,
) -> Callable[[_DescCursorProto], Callable[[Sequence[object]], object]]:
    if cols is not None:
        maker = builder(cols)
        return lambda _cursor: maker
    return lambda cursor: builder(extract_cursor_columns(cursor))


_TX_STATUS_BYTES: dict[int, bytes] = {0: b"I", 2: b"T", 3: b"E"}


def build_tx_status_bytes(status: int) -> bytes:
    return _TX_STATUS_BYTES.get(status, b"?")


def merge_startup_options(dsn_options: str | None, extra_options: str | None) -> str | None:
    return (
        f"{dsn_options} {extra_options}"
        if extra_options and dsn_options
        else (dsn_options or extra_options)
    )


def merge_flush_summaries(
    flushes: list[BatchFlushSummary],
    *,
    err_sqlstate: str | None = None,
    err_message: str | None = None,
) -> BatchFlushSummary | None:
    if not flushes and err_sqlstate is None:
        return None
    stmts = [s for f in flushes for s in f.statements]
    wall = sum(f.wall_us for f in flushes)
    if not stmts and err_sqlstate is None:
        return None
    if err_sqlstate is not None:
        stmts = [
            ExecutedStmtInfo(
                sql=s.sql, op_tag=s.op_tag, shape_hash=s.shape_hash, prepared_hit=s.prepared_hit
            )
            for s in stmts
        ]
    return BatchFlushSummary(
        sync_count=1,
        wall_us=max(1, wall),
        statements=tuple(stmts),
        error_sqlstate=err_sqlstate,
        error_message=err_message,
    )


def parse_command_tag_rows(tag: str) -> int:
    """Extract affected row count from PG CommandComplete tags like 'INSERT 0 3' or 'UPDATE 2'."""
    parts = tag.rsplit(" ", 1)
    return int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else 0


_KV_PASSWORD_RE = re.compile(r"(?i)(^|\s)(password\s*=\s*)(?:'(?:\\.|[^'])*'|\S+)")
_QUERY_PASSWORD_RE = re.compile(r"(?i)(^|&)(password=)[^&]*")


def redact_dsn(dsn: str) -> str:
    """Return a display-safe DSN with any password replaced by '***' (URI or libpq conninfo)."""
    try:
        parsed = urlparse(dsn)
    except ValueError:
        return "<invalid-dsn>"
    if not parsed.scheme:
        return _KV_PASSWORD_RE.sub(r"\1\2***", dsn)
    netloc = parsed.netloc
    if "@" in netloc:
        userinfo, hostpart = netloc.rsplit("@", 1)
        if ":" in userinfo:
            netloc = f"{userinfo.split(':', 1)[0]}:***@{hostpart}"
    query = _QUERY_PASSWORD_RE.sub(r"\1\2***", parsed.query) if parsed.query else parsed.query
    return (
        dsn
        if (netloc == parsed.netloc and query == parsed.query)
        else urlunparse(parsed._replace(netloc=netloc, query=query))
    )
