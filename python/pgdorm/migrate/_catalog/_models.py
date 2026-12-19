"""Catalog snapshot models, migration enums/errors, JSON serde, and type/SQL normalizers."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import MISSING, Field, dataclass, fields, is_dataclass
from enum import IntEnum, StrEnum
from functools import cache
from typing import ClassVar, Protocol, Self, get_type_hints

from pgdorm.migrate._catalog._ident_norm import (
    collapse_ws_outside_quotes,
    lowercase_outside_quotes,
    unquote_simple_idents,
)
from pgdorm.model import PgdormError

type JsonScalar = bool | int | float | str | None
type JsonData = JsonScalar | Sequence[JsonData] | Mapping[str, JsonData]
type JsonDict = dict[str, JsonData]

PGDORM_SCHEMA = "_pgdorm"
PG_MAX_IDENT_BYTES = 63

# fmt: off
_SPARSE_DEFAULTS = frozenset({
    "column_orders", "deferrable", "initially_deferred", "period",
    "server_managed", "nulls_not_distinct", "comment", "collation", "unlogged",
    "opclasses", "include", "exprs", "storage_params", "excludes",
    "rls_enabled", "rls_forced", "policies",
})
# fmt: on


class _DataclassProto(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


class _FromDictProto[T](Protocol):
    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> T: ...


# typing-boundary: stdlib dataclasses.is_dataclass/fields accepts arbitrary dataclass instances
def to_json_data(obj: object) -> JsonData:
    if is_dataclass(obj) and not isinstance(obj, type):
        return dataclass_to_json_dict(obj)
    if isinstance(obj, Mapping):
        return {str(k): to_json_data(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (tuple, list)):
        return [to_json_data(item) for item in obj]
    if isinstance(obj, StrEnum):
        return obj.value
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    raise TypeError(f"Unsupported value in migration JSON data: {type(obj).__name__}")


def dataclass_to_json_dict(obj: _DataclassProto) -> JsonDict:
    return {
        f.name: to_json_data(getattr(obj, f.name))
        for f in fields(obj)
        if not (f.name in _SPARSE_DEFAULTS and not getattr(obj, f.name))
        and not (f.name == "using" and f.default == "btree" and getattr(obj, f.name) == "btree")
        and not (f.name == "enforced" and f.default is True and getattr(obj, f.name) is True)
    }


def _opt_str(val: JsonData) -> str | None:
    return None if val is None else str(val)


def _as_seq(val: JsonData, field_name: str) -> Sequence[JsonData]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return val
    raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")


def _str_tuple(val: JsonData) -> tuple[str, ...]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return tuple(str(x) for x in val)
    raise TypeError(f"Expected sequence of strings, got {type(val).__name__}")


def _as_mapping(val: JsonData, field_name: str) -> Mapping[str, JsonData]:
    if isinstance(val, Mapping):
        return val
    raise TypeError(f"Expected mapping for {field_name!r}, got {type(val).__name__}")


def _as_mapping_seq(val: JsonData, field_name: str) -> tuple[Mapping[str, JsonData], ...]:
    return tuple(_as_mapping(item, field_name) for item in _as_seq(val, field_name))


def _from_seq[T](
    data: Mapping[str, JsonData], key: str, cls: type[_FromDictProto[T]]
) -> tuple[T, ...]:
    return tuple(cls.from_dict(d) for d in _as_mapping_seq(data.get(key, ()), key))


def _as_str_pairs(val: JsonData, field_name: str) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for item in _as_seq(val, field_name):
        seq = _as_seq(item, field_name)
        if len(seq) != 2:
            raise TypeError(f"Expected 2-item pair in {field_name!r}, got {item!r}")
        pairs.append((str(seq[0]), str(seq[1])))
    return tuple(pairs)


class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3


class MigrationEventTypeEnum(IntEnum):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    BASELINE = 5
    DRIFT = 6
    STEP_SKIP = 7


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

VARCHAR_LEN_RE = re.compile(r"^(?:character varying|varchar)\s*\((\d+)\)$", re.IGNORECASE)
CHAR_LEN_RE = re.compile(r"^(?:character|char|bpchar)\s*\((\d+)\)$", re.IGNORECASE)
NUMERIC_PREC_RE = re.compile(
    r"^(?:numeric|decimal)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$", re.IGNORECASE
)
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
_SQL_CANON_LITERALS: frozendict[str, str] = frozendict(
    {
        "current_timestamp": "now()",
        "now()": "now()",
        "current_date": "CURRENT_DATE",
        "true": "true",
        "false": "false",
    }
)


def normalize_pg_type(raw: str) -> str:
    """Normalize PostgreSQL type aliases into the canonical `format_type()` spelling."""
    s = " ".join(lowercase_outside_quotes(raw.strip()).split())
    if s.startswith("custom:"):
        s = s.removeprefix("custom:").strip()
    if m := _ARRAY_RE.match(s):
        return f"{normalize_pg_type(m.group(1))}[]"
    if s in _TYPE_ALIASES:
        return _TYPE_ALIASES[s]
    if m := VARCHAR_LEN_RE.match(s):
        out = f"character varying({m.group(1)})"
    elif m := CHAR_LEN_RE.match(s):
        out = f"character({m.group(1)})"
    elif m := NUMERIC_PREC_RE.match(s):
        out = f"numeric({m.group(1)},{m.group(2) if m.group(2) is not None else '0'})"
    elif m := _TIMESTAMP_PREC_RE.match(s):
        base, tz_flag, prec, tz_clause = m.group(1).lower(), m.group(2), m.group(3), m.group(4)
        with_tz = bool(tz_flag) or (tz_clause is not None and tz_clause.lower() == "with")
        out = f"{base}({prec}) {'with' if with_tz else 'without'} time zone"
    else:
        out = s
    return out


def _balanced_outer_parens(s: str) -> bool:
    depth, in_single = 0, False
    for i, ch in enumerate(s):
        if ch == "'":
            in_single = not in_single
        elif not in_single and ch in "()":
            depth += 1 if ch == "(" else -1
            if depth == 0 and i < len(s) - 1:
                return False
    return depth == 0


def _strip_outer_parens(s: str) -> str:
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    return s


def normalize_sql_expr(expr: str | None) -> str | None:
    """Canonicalize PG default/check/index expressions so live introspection matches IR."""
    if expr is None:
        return None
    s = _strip_outer_parens(collapse_ws_outside_quotes(expr))
    if not _EMPTY_ARRAY_CAST_RE.match(s):
        s = _strip_outer_parens(_CAST_SUFFIX_RE.sub("", s).strip())
    s = unquote_simple_idents(s)
    return _SQL_CANON_LITERALS.get(s.lower(), s)


_OPCLASS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")


def validate_opclass(opclass: str | None) -> None:
    if opclass is not None and not _OPCLASS_RE.match(opclass):
        raise ValueError(f"Invalid index opclass {opclass!r}: expected a PostgreSQL identifier")


def _strip_quoted(expr: str) -> str:
    out: list[str] = []
    quote = ""
    for ch in expr:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        else:
            out.append(ch)
    if quote:
        raise ValueError("unclosed SQL quote")
    return "".join(out)


def validate_sql_fragment(expr: str | None, *, label: str) -> None:
    if not expr:
        return
    try:
        unquoted = _strip_quoted(expr)
    except ValueError as exc:
        raise ValueError(f"Invalid {label}: {exc}") from None
    if ";" in unquoted:
        raise ValueError(f"Invalid {label}: multiple SQL statements are forbidden")
    depth = 0
    for ch in unquoted:
        if ch in "()":
            depth += 1 if ch == "(" else -1
            if depth < 0:
                raise ValueError(f"Invalid {label}: unbalanced parentheses")
    if depth != 0:
        raise ValueError(f"Invalid {label}: unbalanced parentheses")


def normalize_sql_sig(expr: str | None) -> str | None:
    """Canonicalize a SQL expression for equality comparison while preserving literal case."""
    s = normalize_sql_expr(expr)
    return lowercase_outside_quotes(s) if s else None


type _SnapDecoder = Callable[[Mapping[str, JsonData]], object]


def _snap_str_decoder(name: str, default: object) -> _SnapDecoder:
    if default is not MISSING:
        return lambda d: str(d.get(name, default))
    return lambda d: str(d[name])


def _snap_field_decoder(name: str, ann: object, default: object) -> _SnapDecoder:
    if ann is str:
        return _snap_str_decoder(name, default)
    if ann == str | None:
        return lambda d: _opt_str(d.get(name))
    if ann is bool:
        return (
            (lambda d: bool(d.get(name, default)))
            if default is not MISSING
            else (lambda d: bool(d[name]))
        )
    if ann == tuple[str, ...]:
        return (
            (lambda d: _str_tuple(d.get(name, ())))
            if default is not MISSING
            else (lambda d: _str_tuple(d[name]))
        )
    raise TypeError(f"Unsupported snapshot field {name!r}: {ann!r}")  # pragma: no cover


@cache
def _snap_decoders(cls: type[object]) -> tuple[tuple[str, _SnapDecoder], ...]:
    hints = get_type_hints(cls)
    return tuple(
        (f.name, _snap_field_decoder(f.name, hints[f.name], f.default))
        for f in fields(cls)  # ty: ignore[invalid-argument-type]
    )


class _ToDictMixin:
    __slots__ = ()

    def to_dict(self: _DataclassProto) -> JsonDict:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> Self:
        return cls(**{name: dec(data) for name, dec in _snap_decoders(cls)})


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlColSpec:
    name: str
    pg_type: str
    nullable: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    collation: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlCheckSpec:
    name: str
    expr_sql: str
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicyDdlSpec:
    schema: str
    table: str
    name: str
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: str = "ALL"
    permissive: bool = True
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollationDdlSpec:
    schema: str
    name: str
    provider: str
    locale: str
    deterministic: bool = True
    if_not_exists: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot(_ToDictMixin):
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
    collation: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> ColumnSnapshot:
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
            collation=_opt_str(data.get("collation")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot(_ToDictMixin):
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
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_ToDictMixin):
    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludeSnapshot(_ToDictMixin):
    name: str
    using: str = "gist"
    elements: tuple[tuple[str, str], ...]
    where_sql: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> ExcludeSnapshot:
        return cls(
            name=str(data["name"]),
            using=str(data.get("using", "gist")),
            elements=_as_str_pairs(data["elements"], "elements"),
            where_sql=_opt_str(data.get("where_sql")),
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
    opclasses: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    exprs: tuple[str | None, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> IndexSnapshot:
        raw_exprs = data.get("exprs", ())
        exprs = tuple(_opt_str(e) for e in _as_seq(raw_exprs, "exprs")) if raw_exprs else ()
        raw_opclasses = data.get("opclasses", ())
        opclasses = (
            tuple(_opt_str(o) for o in _as_seq(raw_opclasses, "opclasses")) if raw_opclasses else ()
        )
        raw_include = data.get("include", ())
        include = _str_tuple(raw_include) if raw_include else ()
        raw_params = data.get("storage_params", ())
        storage_params = _as_str_pairs(raw_params, "storage_params") if raw_params else ()
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            column_orders=_str_tuple(data.get("column_orders", ())),
            unique=bool(data.get("unique", False)),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
            where_sql=_opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
            using=str(data.get("using", "btree")),
            opclasses=opclasses,
            include=include,
            exprs=exprs,
            storage_params=storage_params,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot(_ToDictMixin):
    """Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE)."""

    name: str
    access_method: str
    indexdef: str
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot(_ToDictMixin):
    strategy: str
    columns: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> PartitionSnapshot:
        return cls(strategy=str(data["strategy"]).upper(), columns=_str_tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot(_ToDictMixin):
    """PostgreSQL row-level security policy snapshot."""

    name: str
    permissive: bool = True
    cmd: str = "ALL"
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class RoleSnapshot(_ToDictMixin):
    """Declarative PostgreSQL capability role snapshot."""

    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSnapshot(_ToDictMixin):
    """PostgreSQL privilege grant snapshot for a role on a schema, table, sequence, or default."""

    role: str
    target_kind: str
    schema: str
    table: str | None = None
    privileges: tuple[str, ...]


def _parse_policies(raw: JsonData) -> tuple[PolicySnapshot, ...]:
    out: list[PolicySnapshot] = []
    for item in _as_seq(raw, "policies"):
        if isinstance(item, str):
            out.append(PolicySnapshot(name=item))
        else:
            out.append(PolicySnapshot.from_dict(_as_mapping(item, "policies")))
    return tuple(sorted(out, key=lambda p: p.name))


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot(_ToDictMixin):
    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...]
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    excludes: tuple[ExcludeSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    unmanaged_indexes: tuple[UnmanagedIndexSnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()
    unlogged: bool = False
    comment: str | None = None
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[PolicySnapshot, ...] = ()

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns or tuple(c.name for c in self.columns if c.primary_key)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> TableSnapshot:
        part_val = data.get("partition_by")
        cols = _from_seq(data, "columns", ColumnSnapshot)
        raw_pk_cols = data.get("primary_key_columns")
        pk_cols = (
            _str_tuple(raw_pk_cols)
            if raw_pk_cols is not None
            else tuple(c.name for c in cols if c.primary_key)
        )
        return cls(
            name=str(data["name"]),
            schema=_opt_str(data.get("schema")),
            columns=cols,
            primary_key_columns=pk_cols,
            primary_key_name=_opt_str(data.get("primary_key_name")),
            foreign_keys=_from_seq(data, "foreign_keys", FkSnapshot),
            unique_constraints=_from_seq(data, "unique_constraints", UniqueSnapshot),
            checks=_from_seq(data, "checks", CheckSnapshot),
            temporal_constraints=_from_seq(data, "temporal_constraints", TemporalSnapshot),
            excludes=_from_seq(data, "excludes", ExcludeSnapshot),
            indexes=_from_seq(data, "indexes", IndexSnapshot),
            unmanaged_indexes=_from_seq(data, "unmanaged_indexes", UnmanagedIndexSnapshot),
            preserved_constraints=_str_tuple(data.get("preserved_constraints", ())),
            partition_by=PartitionSnapshot.from_dict(_as_mapping(part_val, "partition_by"))
            if part_val
            else None,
            type_seeds=_as_str_pairs(data.get("type_seeds", ()), "type_seeds"),
            unlogged=bool(data.get("unlogged", False)),
            comment=_opt_str(data.get("comment")),
            rls_enabled=bool(data.get("rls_enabled", False)),
            rls_forced=bool(data.get("rls_forced", False)),
            policies=_parse_policies(data.get("policies", ())),
        )
