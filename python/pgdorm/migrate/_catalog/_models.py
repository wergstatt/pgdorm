"""Catalog snapshot models, migration enums/errors, JSON serde, and type/SQL normalizers."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import MISSING, Field, dataclass, fields, is_dataclass
from enum import IntEnum, StrEnum
from functools import cache
from typing import ClassVar, Protocol, Self, get_type_hints

from pgdorm.enums import IndexMethod, IndexOrder, PolicyCmd
from pgdorm.migrate._catalog._ident_norm import (
    collapse_ws_outside_quotes,
    is_builtin_pg_type_base,
    lowercase_outside_quotes,
    peel_array_suffix,
    split_type_schema,
    unquote_simple_idents,
)
from pgdorm.migrate.enums import CollationProvider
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


def _req(data: Mapping[str, JsonData], key: str) -> JsonData:
    return data[key]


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


def normalize_pg_type_for_schema(
    pg_type: str,
    *,
    table_schema: str = "public",
    extra_schemas: frozenset[str] = frozenset(),
) -> str:
    """Canonicalize redundant `pg_catalog.`/`public.`/own/extension schema prefixes on types."""
    norm = normalize_pg_type(pg_type)
    base, arr_suffix = peel_array_suffix(norm)
    nsp, rest = split_type_schema(base)
    if nsp is not None and nsp in {"pg_catalog", "public", table_schema, *extra_schemas}:
        base = rest
    return f"{base}{arr_suffix}"


def is_builtin_pg_type(pg_type: str) -> bool:
    """Return True when `pg_type` names a core `pg_catalog` PostgreSQL type."""
    return is_builtin_pg_type_base(normalize_pg_type(pg_type))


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


_BUILTIN_INDEX_METHOD_VALUES = frozenset(m.value for m in IndexMethod)


def normalize_index_using(raw: IndexMethod | str) -> IndexMethod | str:
    """Normalize built-in access methods to `IndexMethod` while preserving custom extension AMs."""
    if isinstance(raw, IndexMethod):
        return raw
    low = str(raw).strip().lower()
    return IndexMethod(low) if low in _BUILTIN_INDEX_METHOD_VALUES else low


def normalize_index_order_enum(raw: IndexOrder | str) -> IndexOrder:
    """Normalize index sort-order values (mapping `'ASC'` to `IndexOrder.ASC`)."""
    if isinstance(raw, IndexOrder):
        return raw
    cleaned = " ".join(str(raw).strip().upper().split())
    return IndexOrder.ASC if cleaned in ("", "ASC") else IndexOrder(cleaned)


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicyDdlSpec:
    schema: str
    table: str
    name: str
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: PolicyCmd = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollationDdlSpec:
    schema: str
    name: str
    provider: CollationProvider
    locale: str
    deterministic: bool = True
    if_not_exists: bool = True
