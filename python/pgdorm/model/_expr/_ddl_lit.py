"""DDL/policy literal formatting helpers for `LitNode` values."""

import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import singledispatch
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
from pgdorm.model._expr._pg_markers import EncodedJsonBytes, Interval, Range, dump_json
from pgdorm.model._expr._pg_values import PgType

_UNCAST_STR_TYPES: frozenset[str] = frozenset(
    {"text", "varchar", "jsonpath", "tsvector", "tsquery", "regconfig"}
)
_TEMPORAL_PG_TYPES: frozenset[str] = frozenset(
    {"timestamp", "timestamptz", "date", "time", "interval"}
)
_I64_MAX: int = (1 << 63) - 1


@singledispatch
def format_temporal_for_ddl(val: object) -> str | None:
    _ = val
    return None


@format_temporal_for_ddl.register(datetime)
def _fmt_datetime_ddl(val: datetime) -> str:
    dt = val.astimezone(UTC) if val.tzinfo is not None else val
    s = dt.isoformat(sep=" ")
    return s[:-6] + "+00" if s.endswith("+00:00") else s


@format_temporal_for_ddl.register(date)
def _fmt_date_ddl(val: date) -> str:
    return val.isoformat()


@format_temporal_for_ddl.register(time)
def _fmt_time_ddl(val: time) -> str:
    return val.isoformat()


@format_temporal_for_ddl.register(timedelta)
def _fmt_timedelta_ddl(val: timedelta) -> str:
    us = val.seconds * 1_000_000 + val.microseconds
    return f"0 mon {val.days} day {us} us"


def _emit_temporal_cast(val: object, pg_type: str | None, default_cast: str) -> str:
    formatted = format_temporal_for_ddl(val) or str(val)
    cast_ty = pg_type if pg_type in _TEMPORAL_PG_TYPES else default_cast
    return f"{quote_literal(formatted)}::{cast_ty}"


def _format_range_bound(bound: object) -> str:
    if bound is None:
        return ""
    if isinstance(bound, Enum):
        return str(bound.value)
    temporal = format_temporal_for_ddl(bound)
    return temporal if temporal is not None else str(bound)


def _emit_array_lit_ddl(val: list[object] | tuple[object, ...], pg_type: str | None) -> str:
    elem_ty = pg_type[:-2] if pg_type and pg_type.endswith("[]") else None
    items = ", ".join(emit_lit_ddl(LitNode(value=x, pg_type=elem_ty)) for x in val)
    cast_sql = PgType.parse(pg_type).sql if pg_type else "TEXT[]"
    return f"ARRAY[{items}]::{cast_sql}"


@singledispatch
def _emit_lit_value(val: object, _pg_type: str | None) -> str:
    return quote_literal(str(val))


@_emit_lit_value.register(bool)
def _emit_bool_lit_ddl(val: bool, _pg_type: str | None) -> str:
    return "TRUE" if val else "FALSE"


@_emit_lit_value.register(int)
def _emit_int_lit_ddl(val: int, pg_type: str | None) -> str:
    if pg_type in ("xid", "xid8"):
        return f"'{val}'::{pg_type}"
    if pg_type == "oid8":
        return f"{val}::oid8" if 0 <= val <= _I64_MAX else f"'{val}'::oid8"
    return str(val)


@_emit_lit_value.register(float)
def _emit_float_lit_ddl(val: float, pg_type: str | None) -> str:
    if math.isnan(val) or math.isinf(val):
        cast_ty = "real" if pg_type in ("float4", "real") else "double precision"
        if math.isnan(val):
            return f"'NaN'::{cast_ty}"
        return f"'{'Infinity' if val > 0 else '-Infinity'}'::{cast_ty}"
    return repr(val)


@_emit_lit_value.register(Decimal)
def _emit_decimal_lit_ddl(val: Decimal, _pg_type: str | None) -> str:
    if val.is_nan():
        return "'NaN'::numeric"
    if val.is_infinite():
        return "'Infinity'::numeric" if val > 0 else "'-Infinity'::numeric"
    return str(val)


@_emit_lit_value.register(str)
def _emit_str_lit_ddl(val: str, pg_type: str | None) -> str:
    if pg_type == "pg_lsn":
        return f"{quote_literal(val.upper())}::pg_lsn"
    q = quote_literal(val)
    if pg_type and pg_type not in _UNCAST_STR_TYPES and not pg_type.startswith("varchar("):
        return f"{q}::{pg_type.removeprefix('custom:')}"
    return q


@_emit_lit_value.register(EncodedJsonBytes)
def _emit_encoded_json_lit_ddl(val: EncodedJsonBytes, pg_type: str | None) -> str:
    cast_ty = pg_type if pg_type in ("json", "jsonb") else "jsonb"
    return f"{quote_literal(val.decode('utf-8'))}::{cast_ty}"


@_emit_lit_value.register(bytes)
@_emit_lit_value.register(bytearray)
@_emit_lit_value.register(memoryview)
def _emit_bytes_lit_ddl(val: bytes | bytearray | memoryview, _pg_type: str | None) -> str:
    return f"'\\x{bytes(val).hex()}'::bytea"


@_emit_lit_value.register(IPv4Interface)
@_emit_lit_value.register(IPv6Interface)
def _emit_ip_iface_ddl(val: IPv4Interface | IPv6Interface, _pg_type: str | None) -> str:
    return f"'{val}'::inet"


@_emit_lit_value.register(IPv4Address)
def _emit_ipv4_addr_ddl(val: IPv4Address, _pg_type: str | None) -> str:
    return f"'{val}/32'::inet"


@_emit_lit_value.register(IPv6Address)
def _emit_ipv6_addr_ddl(val: IPv6Address, _pg_type: str | None) -> str:
    return f"'{val}/128'::inet"


@_emit_lit_value.register(IPv4Network)
@_emit_lit_value.register(IPv6Network)
def _emit_ip_net_ddl(val: IPv4Network | IPv6Network, _pg_type: str | None) -> str:
    return f"'{val}'::cidr"


@_emit_lit_value.register(UUID)
def _emit_uuid_lit_ddl(val: UUID, _pg_type: str | None) -> str:
    return f"{quote_literal(str(val))}::uuid"


@_emit_lit_value.register(Interval)
def _emit_interval_lit_ddl(val: Interval, _pg_type: str | None) -> str:
    txt = f"{val.months} months {val.days} days {val.microseconds} us"
    return f"{quote_literal(txt)}::interval"


@_emit_lit_value.register(Point)
def _emit_point_lit_ddl(val: Point, _pg_type: str | None) -> str:
    return f"{quote_literal(str(val))}::point"


@_emit_lit_value.register(Box)
def _emit_box_lit_ddl(val: Box, _pg_type: str | None) -> str:
    return f"{quote_literal(str(val))}::box"


@_emit_lit_value.register(list)
def _emit_list_lit_ddl(val: list[object], pg_type: str | None) -> str:
    return _emit_array_lit_ddl(val, pg_type)


@_emit_lit_value.register(tuple)
def _emit_tuple_lit_ddl(val: tuple[object, ...], pg_type: str | None) -> str:
    if pg_type == "tid" and len(val) == 2:
        return f"'({val[0]},{val[1]})'::tid"
    return _emit_array_lit_ddl(val, pg_type)


@_emit_lit_value.register(dict)
def _emit_dict_lit_ddl(val: dict[object, object], pg_type: str | None) -> str:
    cast_ty = "json" if pg_type == "json" else "jsonb"
    return f"{quote_literal(dump_json(val))}::{cast_ty}"


@_emit_lit_value.register(datetime)
def _emit_datetime_lit_ddl(val: datetime, pg_type: str | None) -> str:
    default_cast = "timestamptz" if val.tzinfo is not None else "timestamp"
    return _emit_temporal_cast(val, pg_type, default_cast)


@_emit_lit_value.register(date)
def _emit_date_lit_ddl(val: date, pg_type: str | None) -> str:
    return _emit_temporal_cast(val, pg_type, "date")


@_emit_lit_value.register(time)
def _emit_time_lit_ddl(val: time, pg_type: str | None) -> str:
    return _emit_temporal_cast(val, pg_type, "time")


@_emit_lit_value.register(timedelta)
def _emit_timedelta_lit_ddl(val: timedelta, pg_type: str | None) -> str:
    return _emit_temporal_cast(val, pg_type, "interval")


@_emit_lit_value.register(Range)
def _emit_range_lit_ddl(val: Range[object], pg_type: str | None) -> str:
    cast_ty = pg_type or "daterange"
    if val.empty:
        return f"'empty'::{cast_ty}"
    lo = "[" if val.lower_inc else "("
    hi = "]" if val.upper_inc else ")"
    lo_s = _format_range_bound(val.lower)
    hi_s = _format_range_bound(val.upper)
    return f"{quote_literal(f'{lo}{lo_s},{hi_s}{hi}')}::{cast_ty}"


def emit_lit_ddl(node: LitNode) -> str:
    val = node.value
    if val is None or node.is_null_lit:
        return "NULL"
    if isinstance(val, Enum):
        val = val.value
    return _emit_lit_value(val, node.pg_type)


__all__ = ["emit_lit_ddl", "format_temporal_for_ddl"]
