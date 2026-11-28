import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import Field, dataclass, fields, is_dataclass
from enum import IntEnum
from typing import ClassVar, Protocol, assert_never

from pgdorm._pgdorm import (
    RustCompiledDdl,
    RustCompiledQuery,
)
from pgdorm._pgdorm import (
    clamp_pg_ident as _rust_clamp_pg_ident,
)
from pgdorm.model import JsonObject, JsonValue, PgdormError
from pgdorm.runtime import Transaction


# typing-boundary: stdlib dataclasses.is_dataclass/fields accepts arbitrary dataclass instances
def to_json_data(obj: object) -> JsonValue:
    """Recursively convert frozen dataclasses, tuples, and mappings into JSON-ready values."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_json_data(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): to_json_data(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (tuple, list)):
        return [to_json_data(item) for item in obj]
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    raise TypeError(f"Unsupported value in migration JSON data: {type(obj).__name__}")


class _DataclassProto(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


def dataclass_to_json_dict(obj: _DataclassProto) -> JsonObject:
    return {f.name: to_json_data(getattr(obj, f.name)) for f in fields(obj)}


def _opt_str(val: JsonValue) -> str | None:
    return None if val is None else str(val)


def _str_tuple(val: JsonValue) -> tuple[str, ...]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return tuple(str(x) for x in val)
    raise TypeError(f"Expected sequence of strings, got {type(val).__name__}")


def _as_mapping(val: JsonValue, field_name: str) -> Mapping[str, JsonValue]:
    if isinstance(val, Mapping):
        return val
    raise TypeError(f"Expected mapping for {field_name!r}, got {type(val).__name__}")


def _as_mapping_seq(val: JsonValue, field_name: str) -> tuple[Mapping[str, JsonValue], ...]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")
    return tuple(_as_mapping(item, field_name) for item in val)


def _as_str_pairs(val: JsonValue, field_name: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")
    pairs: list[tuple[str, str]] = []
    for item in val:
        if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) != 2:
            raise TypeError(f"Expected 2-item pair in {field_name!r}, got {item!r}")
        pairs.append((str(item[0]), str(item[1])))
    return tuple(pairs)


PGDORM_SCHEMA = "_pgdorm"
PG_MAX_IDENT_BYTES = 63


class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3
    ROLLED_BACK = 4


class MigrationEventTypeEnum(IntEnum):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    ROLLBACK = 5
    BASELINE = 6
    DRIFT = 7


class HazardLevel(IntEnum):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4

    @property
    def label(self) -> str:
        return self.name.lower()


class LockMode(IntEnum):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5

    @property
    def label(self) -> str:
        return self.name.replace("_", " ")


class CliCommandEnum(IntEnum):
    STATUS = 1
    PLAN = 2
    SYNC = 3
    UPGRADE = 4
    DRIFT = 5
    BASELINE = 6
    HISTORY = 7
    RENDER = 8
    AUDIT = 9
    AUDIT_SCHEMA = 10
    SCAFFOLD = 11
    ADOPT_PLAN = 12


class CliOutcomeEnum(IntEnum):
    RUNNING = 1
    SUCCEEDED = 2
    DRIFTED = 3
    FAILED = 4
    BLOCKED = 5


class MigrationError(PgdormError, RuntimeError):
    """Base error for all `pgdorm.migrate` failures."""


class UnsafeMigrationError(MigrationError):
    """Raised when a plan contains destructive or breaking hazards without explicit opt-in."""

    def __init__(self, message: str, *, hazards: tuple[MigrationHazard, ...]) -> None:
        super().__init__(message)
        self.hazards = hazards


class MigrationLockError(MigrationError):
    """Raised when a migration lease is held by another runner or `lock_timeout` expires."""


class DriftError(MigrationError):
    """Raised when live `pg_catalog` state diverges from the last recorded schema snapshot."""

    def __init__(self, message: str, *, report: DriftReport) -> None:
        super().__init__(message)
        self.report = report


class ChecksumMismatchError(MigrationError):
    """Raised when an already-applied versioned `Migration` was modified after deployment."""


class HistoryDivergenceError(MigrationError):
    """Raised when local versioned migrations disagree with applied DB migration history."""


class AdoptionTargetError(MigrationError):
    """Raised when an `AdoptionMap` fails exact-target validation against live `pg_catalog`."""


_TYPE_ALIASES: dict[str, str] = {
    "int2": "smallint",
    "smallint": "smallint",
    "int4": "integer",
    "int": "integer",
    "integer": "integer",
    "int8": "bigint",
    "bigint": "bigint",
    "float4": "real",
    "real": "real",
    "float8": "double precision",
    "double precision": "double precision",
    "bool": "boolean",
    "boolean": "boolean",
    "text": "text",
    "bytea": "bytea",
    "uuid": "uuid",
    "json": "json",
    "jsonb": "jsonb",
    "date": "date",
    "time": "time without time zone",
    "time without time zone": "time without time zone",
    "timetz": "time with time zone",
    "time with time zone": "time with time zone",
    "timestamptz": "timestamp with time zone",
    "timestamp with time zone": "timestamp with time zone",
    "timestamp": "timestamp without time zone",
    "timestamp without time zone": "timestamp without time zone",
    "bpchar": "character",
    "char": "character",
    "character": "character",
    "varchar": "character varying",
    "character varying": "character varying",
    "int4range": "int4range",
    "int8range": "int8range",
    "numrange": "numrange",
    "daterange": "daterange",
    "tstzrange": "tstzrange",
    "numeric": "numeric",
    "decimal": "numeric",
}

_VARCHAR_RE = re.compile(r"^(?:character varying|varchar)\s*\((\d+)\)$", re.IGNORECASE)
_CHAR_RE = re.compile(r"^(?:character|char|bpchar)\s*\((\d+)\)$", re.IGNORECASE)
_NUMERIC_RE = re.compile(r"^(?:numeric|decimal)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$", re.IGNORECASE)
_TIMESTAMP_PREC_RE = re.compile(
    r"^(timestamp|time)(tz)?\s*\(\s*(\d+)\s*\)(?:\s+(with|without)\s+time\s+zone)?$",
    re.IGNORECASE,
)
_ARRAY_RE = re.compile(r"^(.+)\[\]$")
_CAST_SUFFIX_RE = re.compile(
    r"::(?:text|character varying(?:\(\d+\))?|varchar(?:\(\d+\))?|integer|bigint|smallint"
    r"|numeric(?:\(\d+(?:,\s*\d+)?\))?|double precision|real|boolean|jsonb|json|uuid"
    r"|timestamp with time zone|timestamp without time zone|date|regclass"
    r"|\"?[a-z_][a-z0-9_]*\"?\[\])$",
    re.IGNORECASE,
)
_SIMPLE_QUOTED_IDENT_RE = re.compile(r'"([a-z_][a-z0-9_]*)"')


def _lowercase_outside_quotes(raw: str) -> str:
    if '"' not in raw:
        return raw.lower()
    out: list[str] = []
    in_quotes = False
    for ch in raw:
        if ch == '"':
            in_quotes = not in_quotes
            out.append(ch)
        elif in_quotes:
            out.append(ch)
        else:
            out.append(ch.lower())
    return "".join(out)


def normalize_pg_type(raw: str) -> str:
    """Normalize PostgreSQL type aliases into the canonical `format_type()` spelling."""
    s = " ".join(_lowercase_outside_quotes(raw.strip()).split())
    if s.startswith("custom:"):
        s = s.removeprefix("custom:").strip()
    if m := _ARRAY_RE.match(s):
        return f"{normalize_pg_type(m.group(1))}[]"
    if s in _TYPE_ALIASES:
        return _TYPE_ALIASES[s]
    if m := _VARCHAR_RE.match(s):
        return f"character varying({m.group(1)})"
    if m := _CHAR_RE.match(s):
        return f"character({m.group(1)})"
    if m := _NUMERIC_RE.match(s):
        scale = m.group(2) if m.group(2) is not None else "0"
        return f"numeric({m.group(1)},{scale})"
    if m := _TIMESTAMP_PREC_RE.match(s):
        base = m.group(1).lower()
        tz_flag = m.group(2)
        prec = m.group(3)
        tz_clause = m.group(4)
        with_tz = bool(tz_flag) or (tz_clause is not None and tz_clause.lower() == "with")
        suffix = "with time zone" if with_tz else "without time zone"
        return f"{base}({prec}) {suffix}"
    return s


def normalize_sql_expr(expr: str | None) -> str | None:
    """Canonicalize PG default/check/index expressions so live introspection matches IR."""
    if expr is None:
        return None
    s = " ".join(expr.strip().split())
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    s = _CAST_SUFFIX_RE.sub("", s).strip()
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    s = _SIMPLE_QUOTED_IDENT_RE.sub(r"\1", s)
    low = s.lower()
    if low in ("current_timestamp", "now()"):
        return "now()"
    if low in ("true", "false"):
        return low
    return s


def _balanced_outer_parens(s: str) -> bool:
    depth = 0
    in_single = False
    for i, ch in enumerate(s):
        if ch == "'":
            in_single = not in_single
        elif not in_single:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    return False
    return depth == 0


def clamp_pg_ident(name: str) -> str:
    """Deterministically clamp auto-generated PostgreSQL identifiers to <= 63 UTF-8 bytes."""
    return _rust_clamp_pg_ident(name)


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot:
    name: str
    pg_type: str
    nullable: bool = False
    not_null_constraint: str | None = None
    not_null_validated: bool = True
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ColumnSnapshot:
        return cls(
            name=str(data["name"]),
            pg_type=normalize_pg_type(str(data["pg_type"])),
            nullable=bool(data.get("nullable", False)),
            not_null_constraint=_opt_str(data.get("not_null_constraint")),
            not_null_validated=bool(data.get("not_null_validated", True)),
            primary_key=bool(data.get("primary_key", False)),
            identity=bool(data.get("identity", False)),
            default_sql=_opt_str(data.get("default_sql")),
            generated_expr=_opt_str(data.get("generated_expr")),
            generated_stored=bool(data.get("generated_stored", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot:
    name: str
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    validated: bool = True

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> FkSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            ref_schema=_opt_str(data.get("ref_schema")),
            ref_table=str(data["ref_table"]),
            ref_columns=_str_tuple(data["ref_columns"]),
            on_delete=_opt_str(data.get("on_delete")),
            validated=bool(data.get("validated", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot:
    name: str
    columns: tuple[str, ...]

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UniqueSnapshot:
        return cls(name=str(data["name"]), columns=_str_tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot:
    name: str
    expr_sql: str
    validated: bool = True

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CheckSnapshot:
        return cls(
            name=str(data["name"]),
            expr_sql=str(data["expr_sql"]),
            validated=bool(data.get("validated", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TemporalSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            range_column=str(data["range_column"]),
            is_primary_key=bool(data["is_primary_key"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    where_sql: str | None = None
    valid: bool = True

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> IndexSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            unique=bool(data.get("unique", False)),
            where_sql=_opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot:
    """Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE)."""

    name: str
    access_method: str
    indexdef: str
    reason: str

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UnmanagedIndexSnapshot:
        return cls(
            name=str(data["name"]),
            access_method=str(data["access_method"]),
            indexdef=str(data["indexdef"]),
            reason=str(data["reason"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: str
    columns: tuple[str, ...]

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> PartitionSnapshot:
        return cls(strategy=str(data["strategy"]).upper(), columns=_str_tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot:
    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...]
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    unmanaged_indexes: tuple[UnmanagedIndexSnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()

    def pk_columns(self) -> tuple[str, ...]:
        """Return primary key columns in index key order (fallback to column declaration order)."""
        return self.primary_key_columns or tuple(c.name for c in self.columns if c.primary_key)

    def column_map(self) -> dict[str, ColumnSnapshot]:
        return {c.name: c for c in self.columns}

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TableSnapshot:
        part_val = data.get("partition_by")
        raw_cols = _as_mapping_seq(data.get("columns", ()), "columns")
        raw_fks = _as_mapping_seq(data.get("foreign_keys", ()), "foreign_keys")
        raw_uqs = _as_mapping_seq(data.get("unique_constraints", ()), "unique_constraints")
        raw_chks = _as_mapping_seq(data.get("checks", ()), "checks")
        raw_tcs = _as_mapping_seq(data.get("temporal_constraints", ()), "temporal_constraints")
        raw_idxs = _as_mapping_seq(data.get("indexes", ()), "indexes")
        raw_unmanaged = _as_mapping_seq(data.get("unmanaged_indexes", ()), "unmanaged_indexes")
        seeds = _as_str_pairs(data.get("type_seeds", ()), "type_seeds")
        cols = tuple(ColumnSnapshot.from_dict(c) for c in raw_cols)
        raw_pk_cols = data.get("primary_key_columns")
        pk_cols = (
            _str_tuple(raw_pk_cols)
            if raw_pk_cols is not None
            else tuple(c.name for c in cols if c.primary_key)
        )
        raw_preserved = data.get("preserved_constraints")
        preserved = _str_tuple(raw_preserved) if raw_preserved is not None else ()
        return cls(
            name=str(data["name"]),
            schema=_opt_str(data.get("schema")),
            columns=cols,
            primary_key_columns=pk_cols,
            primary_key_name=_opt_str(data.get("primary_key_name")),
            foreign_keys=tuple(FkSnapshot.from_dict(f) for f in raw_fks),
            unique_constraints=tuple(UniqueSnapshot.from_dict(u) for u in raw_uqs),
            checks=tuple(CheckSnapshot.from_dict(c) for c in raw_chks),
            temporal_constraints=tuple(TemporalSnapshot.from_dict(t) for t in raw_tcs),
            indexes=tuple(IndexSnapshot.from_dict(i) for i in raw_idxs),
            unmanaged_indexes=tuple(UnmanagedIndexSnapshot.from_dict(u) for u in raw_unmanaged),
            preserved_constraints=preserved,
            partition_by=PartitionSnapshot.from_dict(_as_mapping(part_val, "partition_by"))
            if part_val
            else None,
            type_seeds=seeds,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))

    @property
    def invalid_indexes(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            for idx in self.tables[tname].indexes:
                if not idx.valid:
                    found.append((tname, idx.name))
        return tuple(found)

    @property
    def unvalidated_constraints(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            tbl = self.tables[tname]
            for col in tbl.columns:
                if not col.not_null_validated and col.not_null_constraint:
                    found.append((tname, col.not_null_constraint))
            for fk in tbl.foreign_keys:
                if not fk.validated:
                    found.append((tname, fk.name))
            for chk in tbl.checks:
                if not chk.validated:
                    found.append((tname, chk.name))
        return tuple(found)

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SchemaSnapshot:
        raw_tables = _as_mapping(data.get("tables", {}), "tables")
        return cls(
            schema=str(data.get("schema", "public")),
            tables={
                k: TableSnapshot.from_dict(_as_mapping(v, f"tables[{k!r}]"))
                for k, v in sorted(raw_tables.items())
            },
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    table: str | None = None
    message: str
    suggestion: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlAction:
    ddl: RustCompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryAction:
    query: RustCompiledQuery


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonAction:
    name: str
    fn: Callable[[Transaction], Awaitable[None]]


type StepAction = DdlAction | QueryAction | PythonAction


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    action: StepAction
    description: str
    op_kind: str
    target_table: str | None = None
    transactional: bool = True
    separate_tx: bool = False
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    retry_on_lock_timeout: bool = False

    @property
    def sql(self) -> str | None:
        match self.action:
            case DdlAction(ddl=d):
                return d.sql
            case QueryAction(query=q):
                return q.sql
            case PythonAction():
                return None
            case _:
                assert_never(self.action)


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...]
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()

    @property
    def in_sync(self) -> bool:
        return not self.items and not self.invalid_indexes and not self.unvalidated_constraints
