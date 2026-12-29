"""PostgreSQL runtime wire structs, Diagnostic error extractor, and DSN redactor."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse, urlunparse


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
    diag: _DiagnosticProto,
    *,
    fallback_message: str = "",
) -> PgErrorFields:
    """Convert a psycopg Diagnostic object into PgErrorFields."""
    raw_pos = diag.statement_position
    pos_int: int | None = None
    if raw_pos is not None and raw_pos.isdigit():
        pos_int = int(raw_pos)
    return PgErrorFields(
        sqlstate=diag.sqlstate or "",
        message=diag.message_primary or fallback_message,
        severity=diag.severity_nonlocalized or diag.severity,
        detail=diag.message_detail,
        hint=diag.message_hint,
        position=pos_int,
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


@dataclass(frozen=True, kw_only=True, slots=True)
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
    requires_pg19: bool = False
    raw_json: bool = False
    client_json: bool = False
    row_factory_builder: RowFactoryBuilder | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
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


@dataclass(frozen=True, kw_only=True, slots=True)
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


@dataclass(frozen=True, kw_only=True, slots=True)
class HandshakeResult:
    server_version: str
    server_version_num: int
    backend_pid: int
    tls_active: bool
    channel_binding: bool


def parse_command_tag_rows(tag: str) -> int:
    """Extract affected row count from PG CommandComplete tags like 'INSERT 0 3' or 'UPDATE 2'."""
    parts = tag.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return int(parts[1])
    return 0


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
            user = userinfo.split(":", 1)[0]
            netloc = f"{user}:***@{hostpart}"
    query = _QUERY_PASSWORD_RE.sub(r"\1\2***", parsed.query) if parsed.query else parsed.query
    if netloc == parsed.netloc and query == parsed.query:
        return dsn
    return urlunparse(parsed._replace(netloc=netloc, query=query))
