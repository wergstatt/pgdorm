"""PostgreSQL `Interval`, `Range[T]`, and canonical JSON serialization (`dump_json`)."""

import dataclasses
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import get_args
from uuid import UUID

from pgdorm.model._expr._errors import SchemaLintError
from pgdorm.model._expr._geom import _SchemaHandlerProto

SYSTEM_XID_COLS: tuple[str, str] = ("xmin", "xmax")

_PG_OID_SQL: dict[str, tuple[str, int, int]] = {
    "bool": ("BOOLEAN", 16, 1000),
    "bytea": ("BYTEA", 17, 1001),
    "char": ('"char"', 18, 1002),
    "name": ("NAME", 19, 1003),
    "int8": ("BIGINT", 20, 1016),
    "int2": ("SMALLINT", 21, 1005),
    "int2vector": ("INT2VECTOR", 22, 1006),
    "int4": ("INTEGER", 23, 1007),
    "text": ("TEXT", 25, 1009),
    "oid": ("OID", 26, 1028),
    "tid": ("TID", 27, 1010),
    "xid": ("XID", 28, 1011),
    "oidvector": ("OIDVECTOR", 30, 1013),
    "json": ("JSON", 114, 199),
    "point": ("point", 600, 1017),
    "box": ("box", 603, 1020),
    "cidr": ("CIDR", 650, 651),
    "float4": ("REAL", 700, 1021),
    "float8": ("DOUBLE PRECISION", 701, 1022),
    "inet": ("INET", 869, 1041),
    "varchar": ("VARCHAR", 1043, 1015),
    "date": ("DATE", 1082, 1182),
    "time": ("TIME", 1083, 1183),
    "timestamp": ("TIMESTAMP", 1114, 1115),
    "timestamptz": ("TIMESTAMPTZ", 1184, 1185),
    "interval": ("INTERVAL", 1186, 1187),
    "numeric": ("NUMERIC", 1700, 1231),
    "uuid": ("UUID", 2950, 2951),
    "void": ("VOID", 2278, 0),
    "pg_lsn": ("PG_LSN", 3220, 3221),
    "tsvector": ("TSVECTOR", 3614, 3643),
    "tsquery": ("TSQUERY", 3615, 3645),
    "regconfig": ("REGCONFIG", 3734, 3735),
    "jsonb": ("JSONB", 3802, 3807),
    "int4range": ("INT4RANGE", 3904, 3905),
    "numrange": ("NUMRANGE", 3906, 3907),
    "tsrange": ("TSRANGE", 3908, 3909),
    "tstzrange": ("TSTZRANGE", 3910, 3911),
    "daterange": ("DATERANGE", 3912, 3913),
    "int8range": ("INT8RANGE", 3926, 3927),
    "jsonpath": ("JSONPATH", 4072, 4073),
    "int4multirange": ("INT4MULTIRANGE", 4451, 6150),
    "nummultirange": ("NUMMULTIRANGE", 4532, 6151),
    "tsmultirange": ("TSMULTIRANGE", 4533, 6152),
    "tstzmultirange": ("TSTZMULTIRANGE", 4534, 6153),
    "datemultirange": ("DATEMULTIRANGE", 4535, 6155),
    "int8multirange": ("INT8MULTIRANGE", 4536, 6157),
    "xid8": ("XID8", 5069, 271),
    "oid8": ("OID8", 6437, 6442),
}

_PG_ALIAS_TO_CANON: dict[str, str] = {
    "boolean": "bool",
    "smallint": "int2",
    "int": "int4",
    "integer": "int4",
    "bigint": "int8",
    "real": "float4",
    "double precision": "float8",
    "float": "float8",
    "character varying": "text",
    "varchar": "text",
    "timestamp without time zone": "timestamp",
    "timestamp with time zone": "timestamptz",
    "time without time zone": "time",
    "decimal": "numeric",
    '"char"': "char",
}

_VARCHAR_RE = re.compile(r"^(?:varchar|character varying)\((\d+)\)$")
_NUMERIC_RE = re.compile(r"^(?:numeric|decimal)\((\d+)(?:,\s*(\d+))?\)$")
_MALFORMED_BUILTIN_PREFIXES: tuple[str, ...] = (
    "varchar(",
    "character varying(",
    "numeric(",
    "decimal(",
)
_IDENT_PART = r'(?:[a-zA-Z_][a-zA-Z0-9_]*|"(?:[^"\x00]|"")+")'
_CUSTOM_TYPE_RE = re.compile(
    rf"^{_IDENT_PART}(?:\.{_IDENT_PART})?(?:\([a-zA-Z0-9_,\s.\-]+\))?(?:\[\])*$"
)
_JSON_BASE_TYPES = frozenset({"json", "jsonb", "jsonpath"})


def is_forbidden_json_pg_type(raw: str) -> bool:
    s = raw.strip()
    if s.lower().startswith("custom:"):
        s = s[7:].strip()
    while s.endswith("[]"):
        s = s[:-2].strip()
    if "." in s:
        s = s.rsplit(".", 1)[1].strip()
    return s.strip('"').lower() in _JSON_BASE_TYPES


def validate_custom_pg_type(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise SchemaLintError("CustomType pg_type must be a non-empty PostgreSQL type name.")
    cleaned = raw.strip()
    if is_forbidden_json_pg_type(cleaned):
        raise SchemaLintError(
            "JSON/JSONB table columns are forbidden in CustomType/TypeDecorator; "
            "use typed `Col[MyModel] = pg.jsonb()` or normalized child tables."
        )
    if "\x00" in cleaned or not _CUSTOM_TYPE_RE.match(cleaned):
        raise SchemaLintError(f"Invalid custom PostgreSQL type expression: {raw!r}")
    return cleaned


_PG_CANON_SQL_NAME: dict[str, str] = {
    "bool": "boolean",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "float4": "real",
    "float8": "double precision",
}


def _make_pg_type(sql_b: str, canon_b: str, oid_pair: tuple[int, int], dims: int) -> PgType:
    suffix = "[]" * dims
    scalar_oid, arr_oid = oid_pair
    norm_canon = _PG_CANON_SQL_NAME.get(canon_b, canon_b)
    return PgType(
        sql=f"{sql_b}{suffix}",
        canonical=f"{norm_canon}{suffix}",
        oid=arr_oid if dims > 0 else scalar_oid,
        is_array=dims > 0,
        elem_type=f"{norm_canon}{'[]' * (dims - 1)}" if dims > 0 else None,
    )


def _parse_custom_prefix(base: str, dims: int, raw: str) -> PgType:
    inner = base[7:].strip()
    if not inner or "\x00" in inner or not _CUSTOM_TYPE_RE.match(inner):
        raise TypeError(f"Invalid custom PostgreSQL type: {raw!r}")
    known = _PG_OID_SQL.get(inner.lower())
    if known is not None:
        sql_b, s_oid, a_oid = known
        return _make_pg_type(sql_b, f"custom:{inner.lower()}", (s_oid, a_oid), dims)
    return _make_pg_type(inner, f"custom:{inner}", (0, 0), dims)


def _parse_builtin_pg_type(base: str, dims: int, raw: str) -> PgType:
    low = base.lower()
    if m := _VARCHAR_RE.match(low):
        n = m.group(1)
        return _make_pg_type(f"VARCHAR({n})", f"varchar({n})", (1043, 1015), dims)
    if m := _NUMERIC_RE.match(low):
        sql_mod = f"({m.group(1)}, {m.group(2)})" if m.group(2) is not None else f"({m.group(1)})"
        can_mod = f"({m.group(1)},{m.group(2)})" if m.group(2) is not None else f"({m.group(1)})"
        return _make_pg_type(f"NUMERIC{sql_mod}", f"numeric{can_mod}", (1700, 1231), dims)
    if low.startswith(_MALFORMED_BUILTIN_PREFIXES):
        raise TypeError(f"Invalid PostgreSQL type modifier: {raw!r}")
    canon = _PG_ALIAS_TO_CANON.get(low, low)
    if canon in _PG_OID_SQL:
        sql_b, s_oid, a_oid = _PG_OID_SQL[canon]
        return _make_pg_type(sql_b, canon, (s_oid, a_oid), dims)
    if _CUSTOM_TYPE_RE.match(base):
        return _make_pg_type(base, base, (0, 0), dims)
    raise TypeError(f"Unsupported PostgreSQL type: {raw!r}")


@lru_cache(maxsize=512)
def _parse_pg_type_cached(raw: str) -> PgType:
    s = raw.strip()
    if not s:
        raise ValueError("PostgreSQL type name must be non-empty")
    dims = 0
    base = s
    while base.endswith("[]"):
        dims += 1
        base = base[:-2].strip()
    if base.startswith("custom:"):
        return _parse_custom_prefix(base, dims, raw)
    return _parse_builtin_pg_type(base, dims, raw)


@dataclass(frozen=True, kw_only=True, slots=True)
class PgType:
    """Parsed canonical PostgreSQL type descriptor with wire OID and SQL spelling."""

    sql: str
    canonical: str
    oid: int
    is_array: bool = False
    elem_type: str | None = None

    @classmethod
    def parse(cls, raw: str) -> PgType:
        return _parse_pg_type_cached(raw)


_I32_MIN, _I32_MAX = -(2**31), 2**31 - 1
_I64_MIN, _I64_MAX = -(2**63), 2**63 - 1


def _check_int_range(val: object, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Interval.{name} must be an int, got {type(val).__name__}")
    if val < lo or val > hi:
        raise OverflowError(f"Interval.{name} out of range [{lo}, {hi}]: {val}")
    return val


@dataclass(frozen=True, kw_only=True, slots=True)
class Interval:
    """Lossless PostgreSQL `interval` value (`months`, `days`, `microseconds`)."""

    months: int = 0
    days: int = 0
    microseconds: int = 0

    def __post_init__(self) -> None:
        _check_int_range(self.months, "months", _I32_MIN, _I32_MAX)
        _check_int_range(self.days, "days", _I32_MIN, _I32_MAX)
        _check_int_range(self.microseconds, "microseconds", _I64_MIN, _I64_MAX)

    @classmethod
    def from_timedelta(cls, td: timedelta) -> Interval:
        us = td.seconds * 1_000_000 + td.microseconds
        return cls(days=td.days, microseconds=us)

    def to_timedelta(self) -> timedelta:
        if self.months != 0:
            raise ValueError(
                f"Cannot losslessly convert month-bearing Interval(months={self.months}) "
                "to datetime.timedelta."
            )
        return timedelta(days=self.days, microseconds=self.microseconds)


class Range[T]:
    """PostgreSQL discrete/continuous range value (`daterange`, `int4range`, `tstzrange`, ...)."""

    __slots__ = ("empty", "lower", "lower_inc", "upper", "upper_inc")
    lower: T | None
    upper: T | None
    lower_inc: bool
    upper_inc: bool
    empty: bool

    def __init__(
        self,
        lower: T | None = None,
        upper: T | None = None,
        *,
        lower_inc: bool = True,
        upper_inc: bool = False,
        empty: bool = False,
    ) -> None:
        if empty:
            object.__setattr__(self, "lower", None)
            object.__setattr__(self, "upper", None)
            object.__setattr__(self, "lower_inc", False)
            object.__setattr__(self, "upper_inc", False)
            object.__setattr__(self, "empty", True)
        else:
            object.__setattr__(self, "lower", lower)
            object.__setattr__(self, "upper", upper)
            object.__setattr__(self, "lower_inc", bool(lower_inc))
            object.__setattr__(self, "upper_inc", bool(upper_inc))
            object.__setattr__(self, "empty", False)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Range is immutable (cannot set {name!r})")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Range):
            return (self.empty, self.lower, self.upper, self.lower_inc, self.upper_inc) == (
                other.empty,
                other.lower,
                other.upper,
                other.lower_inc,
                other.upper_inc,
            )
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.empty, self.lower, self.upper, self.lower_inc, self.upper_inc))

    def __repr__(self) -> str:
        if self.empty:
            return "Range(empty=True)"
        return (
            f"Range(lower={self.lower!r}, upper={self.upper!r}, "
            f"lower_inc={self.lower_inc!r}, upper_inc={self.upper_inc!r})"
        )

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: _SchemaHandlerProto
    ) -> object:
        from pydantic import GetCoreSchemaHandler  # noqa: PLC0415
        from pydantic_core import core_schema as cs  # noqa: PLC0415

        assert isinstance(handler, GetCoreSchemaHandler)
        args = get_args(source_type)
        elem_schema = handler.generate_schema(args[0]) if args else cs.any_schema()
        td_schema = cs.typed_dict_schema(
            {
                "lower": cs.typed_dict_field(cs.nullable_schema(elem_schema), required=False),
                "upper": cs.typed_dict_field(cs.nullable_schema(elem_schema), required=False),
                "lower_inc": cs.typed_dict_field(cs.bool_schema(), required=False),
                "upper_inc": cs.typed_dict_field(cs.bool_schema(), required=False),
                "empty": cs.typed_dict_field(cs.bool_schema(), required=False),
            },
            extra_behavior="forbid",
        )

        def _from_dict(val: dict[str, object]) -> object:
            if val.get("empty"):
                return Range(empty=True)
            return Range(
                lower=val.get("lower"),
                upper=val.get("upper"),
                lower_inc=bool(val.get("lower_inc", True)),
                upper_inc=bool(val.get("upper_inc", False)),
            )

        def _to_dict(r: Range[object]) -> dict[str, object]:
            return {
                "lower": r.lower,
                "upper": r.upper,
                "lower_inc": r.lower_inc,
                "upper_inc": r.upper_inc,
                "empty": r.empty,
            }

        return cs.union_schema(
            [
                cs.is_instance_schema(cls),
                cs.no_info_after_validator_function(_from_dict, td_schema),
            ],
            serialization=cs.plain_serializer_function_ser_schema(_to_dict),
        )


def _json_default(obj: object) -> object:
    if isinstance(obj, Enum):
        val = obj.value
        if isinstance(val, (str, int, float, bool)) or val is None:
            return val
        return _json_default(val)
    if isinstance(
        obj,
        (
            UUID,
            Decimal,
            IPv4Address,
            IPv6Address,
            IPv4Interface,
            IPv6Interface,
            IPv4Network,
            IPv6Network,
        ),
    ):
        return str(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    if "pydantic" in sys.modules:
        from pydantic import BaseModel  # noqa: PLC0415

        if isinstance(obj, BaseModel):
            return obj.model_dump(mode="json")
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


class EncodedJsonBytes(bytes):
    """Pre-validated compact UTF-8 JSON bytes produced by typed `pg.jsonb()` adapters."""

    __slots__ = ()


def dump_json(value: object) -> str:
    """Serialize a Python value to canonical PostgreSQL JSON text (rejects NaN/Inf)."""
    return json.dumps(value, default=_json_default, allow_nan=False)
