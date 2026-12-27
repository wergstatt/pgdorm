"""DDL/policy literal formatting helpers for `LitNode` values."""

import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from uuid import UUID

from pgdorm.model._expr._ast import LitNode
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._idents import quote_literal
from pgdorm.model._expr._pg_markers import Interval, Range, dump_json
from pgdorm.model._expr._pg_type import PgType

_UNCAST_STR_TYPES: frozenset[str] = frozenset(
    {"text", "varchar", "jsonpath", "tsvector", "tsquery", "regconfig"}
)
_I64_MAX: int = (1 << 63) - 1


def format_temporal_for_ddl(val: object) -> str | None:
    if isinstance(val, datetime):
        dt = val.astimezone(UTC) if val.tzinfo is not None else val
        s = dt.isoformat(sep=" ")
        return s[:-6] + "+00" if s.endswith("+00:00") else s
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, time):
        return val.isoformat()
    if isinstance(val, timedelta):
        us = val.seconds * 1_000_000 + val.microseconds
        return f"0 mon {val.days} day {us} us"
    return None


def _emit_str_lit_ddl(val: str, pg_type: str | None) -> str:
    if pg_type == "pg_lsn":
        return f"{quote_literal(val.upper())}::pg_lsn"
    q = quote_literal(val)
    if pg_type and pg_type not in _UNCAST_STR_TYPES and not pg_type.startswith("varchar("):
        return f"{q}::{pg_type.removeprefix('custom:')}"
    return q


def _emit_float_lit_ddl(val: float, pg_type: str | None) -> str:
    if math.isnan(val) or math.isinf(val):
        cast_ty = "real" if pg_type in ("float4", "real") else "double precision"
        if math.isnan(val):
            return f"'NaN'::{cast_ty}"
        return f"'{'Infinity' if val > 0 else '-Infinity'}'::{cast_ty}"
    return repr(val)


def _emit_decimal_lit_ddl(val: Decimal) -> str:
    if val.is_nan():
        return "'NaN'::numeric"
    if val.is_infinite():
        return "'Infinity'::numeric" if val > 0 else "'-Infinity'::numeric"
    return str(val)


def _emit_int_lit_ddl(val: int, pg_type: str | None) -> str:
    if pg_type in ("xid", "xid8"):
        return f"'{val}'::{pg_type}"
    if pg_type == "oid8":
        return f"{val}::oid8" if 0 <= val <= _I64_MAX else f"'{val}'::oid8"
    return str(val)


def _emit_temporal_lit_ddl(val: datetime | date | time | timedelta, pg_type: str | None) -> str:
    formatted = format_temporal_for_ddl(val)
    if formatted is None:
        return quote_literal(str(val))
    if pg_type in ("timestamp", "timestamptz", "date", "time", "interval"):
        cast_ty = pg_type
    elif isinstance(val, datetime):
        cast_ty = "timestamptz" if val.tzinfo is not None else "timestamp"
    elif isinstance(val, date):
        cast_ty = "date"
    elif isinstance(val, time):
        cast_ty = "time"
    else:
        cast_ty = "interval"
    return f"{quote_literal(formatted)}::{cast_ty}"


def _format_range_bound(bound: object) -> str:
    if bound is None:
        return ""
    if isinstance(bound, Enum):
        return str(bound.value)
    temporal = format_temporal_for_ddl(bound)
    return temporal if temporal is not None else str(bound)


def _emit_range_lit_ddl(val: Range[object], pg_type: str | None) -> str:
    cast_ty = pg_type or "daterange"
    if val.empty:
        return f"'empty'::{cast_ty}"
    lo = "[" if val.lower_inc else "("
    hi = "]" if val.upper_inc else ")"
    lo_s = _format_range_bound(val.lower)
    hi_s = _format_range_bound(val.upper)
    return f"{quote_literal(f'{lo}{lo_s},{hi_s}{hi}')}::{cast_ty}"


def _emit_array_lit_ddl(val: list[object] | tuple[object, ...], pg_type: str | None) -> str:
    elem_ty = pg_type[:-2] if pg_type and pg_type.endswith("[]") else None
    items = ", ".join(emit_lit_ddl(LitNode(value=x, pg_type=elem_ty)) for x in val)
    cast_sql = PgType.parse(pg_type).sql if pg_type else "TEXT[]"
    return f"ARRAY[{items}]::{cast_sql}"


def _emit_scalar_lit_ddl(val: object, pg_type: str | None) -> str | None:
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return _emit_int_lit_ddl(val, pg_type)
    if isinstance(val, float):
        return _emit_float_lit_ddl(val, pg_type)
    if isinstance(val, Decimal):
        return _emit_decimal_lit_ddl(val)
    if isinstance(val, str):
        return _emit_str_lit_ddl(val, pg_type)
    return None


def _emit_net_or_bytes_ddl(val: object) -> str | None:
    if isinstance(val, (bytes, bytearray, memoryview)):
        return f"'\\x{bytes(val).hex()}'::bytea"
    if isinstance(val, (IPv4Interface, IPv6Interface)):
        return f"'{val}'::inet"
    if isinstance(val, IPv4Address):
        return f"'{val}/32'::inet"
    if isinstance(val, IPv6Address):
        return f"'{val}/128'::inet"
    if isinstance(val, (IPv4Network, IPv6Network)):
        return f"'{val}'::cidr"
    return None


def _emit_geom_or_interval_ddl(val: object) -> str | None:
    if isinstance(val, UUID):
        return f"{quote_literal(str(val))}::uuid"
    if isinstance(val, Interval):
        txt = f"{val.months} months {val.days} days {val.microseconds} us"
        return f"{quote_literal(txt)}::interval"
    if isinstance(val, (Point, Box)):
        cast_t = "point" if isinstance(val, Point) else "box"
        return f"{quote_literal(str(val))}::{cast_t}"
    return None


def _emit_collection_ddl(val: object, pg_type: str | None) -> str | None:
    if pg_type == "tid" and isinstance(val, tuple) and len(val) == 2:
        return f"'({val[0]},{val[1]})'::tid"
    if isinstance(val, (list, tuple)):
        return _emit_array_lit_ddl(val, pg_type)
    if isinstance(val, dict):
        cast_ty = "json" if pg_type == "json" else "jsonb"
        return f"{quote_literal(dump_json(val))}::{cast_ty}"
    return None


def _emit_rich_lit_ddl(val: object, pg_type: str | None) -> str:
    direct = (
        _emit_net_or_bytes_ddl(val)
        or _emit_geom_or_interval_ddl(val)
        or _emit_collection_ddl(val, pg_type)
    )
    if direct is not None:
        return direct
    if isinstance(val, (datetime, date, time, timedelta)):
        return _emit_temporal_lit_ddl(val, pg_type)
    if isinstance(val, Range):
        return _emit_range_lit_ddl(val, pg_type)
    return quote_literal(str(val))


def emit_lit_ddl(node: LitNode) -> str:
    val = node.value
    if val is None or node.is_null_lit:
        return "NULL"
    if isinstance(val, Enum):
        val = val.value
    scalar = _emit_scalar_lit_ddl(val, node.pg_type)
    if scalar is not None:
        return scalar
    return _emit_rich_lit_ddl(val, node.pg_type)


__all__ = ["emit_lit_ddl", "format_temporal_for_ddl"]
