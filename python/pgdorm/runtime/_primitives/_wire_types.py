"""Low-level PostgreSQL v3 wire message structs and error payload parser."""

from dataclasses import dataclass

_FIELD_SEVERITY = ord("V")
_FIELD_SEVERITY_FALLBACK = ord("S")
_FIELD_SQLSTATE = ord("C")
_FIELD_MESSAGE = ord("M")
_FIELD_DETAIL = ord("D")
_FIELD_HINT = ord("H")
_FIELD_POSITION = ord("P")
_FIELD_SCHEMA = ord("s")
_FIELD_TABLE = ord("t")
_FIELD_COLUMN = ord("c")
_FIELD_DATATYPE = ord("d")
_FIELD_CONSTRAINT = ord("n")
_FIELD_ROUTINE = ord("R")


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


def parse_error_fields(payload: bytes) -> PgErrorFields:
    """Parse PostgreSQL ErrorResponse / NoticeResponse NUL-delimited field pairs."""
    fields: dict[int, str] = {}
    pos = 0
    end = len(payload)
    while pos < end:
        code = payload[pos]
        if code == 0:
            break
        nul = payload.find(0, pos + 1)
        if nul < 0:
            break
        fields[code] = payload[pos + 1 : nul].decode("utf-8", errors="replace")
        pos = nul + 1

    raw_pos = fields.get(_FIELD_POSITION)
    pos_int: int | None = None
    if raw_pos is not None:
        try:
            pos_int = int(raw_pos)
        except ValueError:
            pos_int = None

    return PgErrorFields(
        sqlstate=fields.get(_FIELD_SQLSTATE, ""),
        message=fields.get(_FIELD_MESSAGE, ""),
        severity=fields.get(_FIELD_SEVERITY) or fields.get(_FIELD_SEVERITY_FALLBACK),
        detail=fields.get(_FIELD_DETAIL),
        hint=fields.get(_FIELD_HINT),
        position=pos_int,
        schema_name=fields.get(_FIELD_SCHEMA),
        table_name=fields.get(_FIELD_TABLE),
        column_name=fields.get(_FIELD_COLUMN),
        data_type_name=fields.get(_FIELD_DATATYPE),
        constraint_name=fields.get(_FIELD_CONSTRAINT),
        routine=fields.get(_FIELD_ROUTINE),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDesc:
    name: str
    table_oid: int
    attr_num: int
    type_oid: int
    type_size: int
    type_mod: int
    format_code: int


@dataclass(frozen=True, kw_only=True, slots=True)
class WireStmt:
    sql: str
    params: tuple[bytes | None, ...] = ()
    param_formats: tuple[int, ...] = ()
    param_oids: tuple[int, ...] = ()
    result_binary: bool = True
    result_formats: tuple[int, ...] = ()
    op_tag: str | None = None
    shape_hash: int | None = None
    cacheable: bool = True
    silent: bool = False
    requires_pg19: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class WireStmtResult:
    columns: tuple[ColumnDesc, ...]
    raw_rows: list[bytes]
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
    backend_secret: int
    tls_active: bool
    channel_binding: bool
    is_read_only: bool


def parse_command_tag_rows(tag: str) -> int:
    """Extract affected row count from PG CommandComplete tags like 'INSERT 0 3' or 'UPDATE 2'."""
    parts = tag.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return int(parts[1])
    return 0
