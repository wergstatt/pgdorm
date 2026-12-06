"""Catalog snapshot models, migration enums/errors, JSON serde, and type/SQL normalizers."""

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import Field, dataclass, fields, is_dataclass
from enum import IntEnum
from typing import ClassVar, Protocol

from pgdorm.migrate._catalog._ident_norm import collapse_ws_outside_quotes, unquote_simple_idents
from pgdorm.model import JsonObject, JsonValue, PgdormError

PGDORM_SCHEMA = "_pgdorm"
PG_MAX_IDENT_BYTES = 63

_SPARSE_DEFAULTS = (
    "column_orders",
    "view_dependencies",
    "deferrable",
    "initially_deferred",
    "server_managed",
    "nulls_not_distinct",
    "comment",
    "unlogged",
    "opclass",
    "exprs",
    "schema_comment",
)


class _DataclassProto(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


# typing-boundary: stdlib dataclasses.is_dataclass/fields accepts arbitrary dataclass instances
def to_json_data(obj: object) -> JsonValue:
    if is_dataclass(obj) and not isinstance(obj, type):
        return dataclass_to_json_dict(obj)
    if isinstance(obj, Mapping):
        return {str(k): to_json_data(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (tuple, list)):
        return [to_json_data(item) for item in obj]
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    raise TypeError(f"Unsupported value in migration JSON data: {type(obj).__name__}")


def dataclass_to_json_dict(obj: _DataclassProto) -> JsonObject:
    return {
        f.name: to_json_data(getattr(obj, f.name))
        for f in fields(obj)
        if not (f.name in _SPARSE_DEFAULTS and not getattr(obj, f.name))
        and not (f.name == "using" and getattr(obj, f.name) == "btree")
        and not (f.name == "enforced" and f.default is True and getattr(obj, f.name) is True)
    }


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


@dataclass(frozen=True, kw_only=True, slots=True)
class LockPolicy:
    """Lock timeout, retry, and lease settings for online migration execution."""

    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    lease_seconds: int = 300


class MigrationError(PgdormError, RuntimeError):
    pass


class MigrationLockError(MigrationError):
    pass


class ChecksumMismatchError(MigrationError):
    pass


class HistoryDivergenceError(MigrationError):
    pass


class AdoptionTargetError(MigrationError):
    pass


_TYPE_ALIASES: frozendict[str, str] = frozendict(
    {
        "int2": "smallint",
        "int4": "integer",
        "int": "integer",
        "int8": "bigint",
        "float4": "real",
        "float8": "double precision",
        "bool": "boolean",
        "time": "time without time zone",
        "timetz": "time with time zone",
        "timestamptz": "timestamp with time zone",
        "timestamp": "timestamp without time zone",
        "bpchar": "character",
        "char": "character",
        "varchar": "character varying",
        "decimal": "numeric",
    }
)

_VARCHAR_RE = re.compile(r"^(?:character varying|varchar)\s*\((\d+)\)$", re.IGNORECASE)
_CHAR_RE = re.compile(r"^(?:character|char|bpchar)\s*\((\d+)\)$", re.IGNORECASE)
_NUMERIC_RE = re.compile(r"^(?:numeric|decimal)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$", re.IGNORECASE)
_TIMESTAMP_PREC_RE = re.compile(
    r"^(timestamp|time)(tz)?\s*\(\s*(\d+)\s*\)(?:\s+(with|without)\s+time\s+zone)?$",
    re.IGNORECASE,
)
_ARRAY_RE = re.compile(r"^(.+)\[\]$")
_EMPTY_ARRAY_CAST_RE = re.compile(r"^array\[\s*\]::", re.IGNORECASE)
_CAST_SUFFIX_RE = re.compile(
    r"::(?:text|character varying(?:\(\d+\))?|varchar(?:\(\d+\))?|integer|bigint|smallint"
    r"|numeric(?:\(\d+(?:,\s*\d+)?\))?|double precision|real|boolean|jsonb|json|uuid"
    r"|timestamp with time zone|timestamp without time zone|date|regclass"
    r"|\"?[a-z_][a-z0-9_]*\"?\[\])$",
    re.IGNORECASE,
)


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
        out = f"character varying({m.group(1)})"
    elif m := _CHAR_RE.match(s):
        out = f"character({m.group(1)})"
    elif m := _NUMERIC_RE.match(s):
        scale = m.group(2) if m.group(2) is not None else "0"
        out = f"numeric({m.group(1)},{scale})"
    elif m := _TIMESTAMP_PREC_RE.match(s):
        base, tz_flag, prec, tz_clause = m.group(1).lower(), m.group(2), m.group(3), m.group(4)
        with_tz = bool(tz_flag) or (tz_clause is not None and tz_clause.lower() == "with")
        suffix = "with time zone" if with_tz else "without time zone"
        out = f"{base}({prec}) {suffix}"
    else:
        out = s
    return out


def normalize_sql_expr(expr: str | None) -> str | None:
    """Canonicalize PG default/check/index expressions so live introspection matches IR."""
    if expr is None:
        return None
    s = collapse_ws_outside_quotes(expr)
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    if not _EMPTY_ARRAY_CAST_RE.match(s):
        s = _CAST_SUFFIX_RE.sub("", s).strip()
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    s = unquote_simple_idents(s)
    low = s.lower()
    if low in ("current_timestamp", "now()"):
        return "now()"
    if low == "current_date":
        return "CURRENT_DATE"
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


def normalize_sql_body(sql: str) -> str:
    """Collapse whitespace and strip trailing semicolons for deterministic SQL comparison."""
    return " ".join(sql.strip().split()).rstrip(";")


def sql_body_sha256(sql: str) -> str:
    """Return the SHA-256 hex digest of a normalized SQL definition."""
    return hashlib.sha256(normalize_sql_body(sql).encode("utf-8")).hexdigest()


def identity_args_sig8(identity_args: str) -> str:
    """Return the 8-hex-char SHA-256 of normalized PostgreSQL identity arguments."""
    norm = " ".join(identity_args.strip().lower().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]


class _ToDictMixin:
    __slots__ = ()

    def to_dict(self: _DataclassProto) -> JsonObject:
        return dataclass_to_json_dict(self)


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlColSpec:
    name: str
    pg_type: str
    nullable: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlCheckSpec:
    name: str
    expr_sql: str
    enforced: bool = True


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
    server_managed: bool = False
    comment: str | None = None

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
            server_managed=bool(data.get("server_managed", False)),
            comment=_opt_str(data.get("comment")),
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
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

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
            deferrable=bool(data.get("deferrable", False)),
            initially_deferred=bool(data.get("initially_deferred", False)),
            enforced=bool(data.get("enforced", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UniqueSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_ToDictMixin):
    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CheckSnapshot:
        return cls(
            name=str(data["name"]),
            expr_sql=str(data["expr_sql"]),
            validated=bool(data.get("validated", True)),
            enforced=bool(data.get("enforced", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TemporalSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            range_column=str(data["range_column"]),
            is_primary_key=bool(data["is_primary_key"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[str, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None
    valid: bool = True
    using: str = "btree"
    opclass: str | None = None
    exprs: tuple[str | None, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> IndexSnapshot:
        raw_exprs = data.get("exprs")
        exprs = (
            tuple(_opt_str(e) for e in raw_exprs)
            if isinstance(raw_exprs, Sequence) and not isinstance(raw_exprs, (str, bytes))
            else ()
        )
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            column_orders=_str_tuple(data["column_orders"]) if "column_orders" in data else (),
            unique=bool(data.get("unique", False)),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
            where_sql=_opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
            using=str(data.get("using", "btree")),
            opclass=_opt_str(data.get("opclass")),
            exprs=exprs,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot(_ToDictMixin):
    """Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE)."""

    name: str
    access_method: str
    indexdef: str
    reason: str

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
    unlogged: bool = False
    comment: str | None = None

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns or tuple(c.name for c in self.columns if c.primary_key)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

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
            unlogged=bool(data.get("unlogged", False)),
            comment=_opt_str(data.get("comment")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FunctionSnapshot(_ToDictMixin):
    schema: str
    name: str
    identity_args: str = ""
    definition: str = ""
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.schema, self.name, " ".join(self.identity_args.strip().lower().split()))

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> FunctionSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            identity_args=str(data.get("identity_args", "")),
            definition=str(data.get("definition", "")),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ViewSnapshot(_ToDictMixin):
    schema: str
    name: str
    definition: str = ""
    materialized: bool = False
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema, self.name)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ViewSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            definition=str(data.get("definition", "")),
            materialized=bool(data.get("materialized", False)),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerSnapshot(_ToDictMixin):
    schema: str
    table: str
    name: str
    definition: str = ""
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.schema, self.table, self.name)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TriggerSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            table=str(data["table"]),
            name=str(data["name"]),
            definition=str(data.get("definition", "")),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SequenceSnapshot(_ToDictMixin):
    schema: str
    name: str
    data_type: str = "bigint"
    start_value: int = 1
    increment_by: int = 1
    cycle: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SequenceSnapshot:
        sv = data.get("start_value", 1)
        inc = data.get("increment_by", 1)
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            data_type=str(data.get("data_type", "bigint")),
            start_value=sv if isinstance(sv, int) else int(str(sv)),
            increment_by=inc if isinstance(inc, int) else int(str(inc)),
            cycle=bool(data.get("cycle", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class EnumSnapshot(_ToDictMixin):
    schema: str
    name: str
    labels: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> EnumSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            labels=_str_tuple(data.get("labels", ())),
        )
