"""Parameter validation, deterministic OID wrapping, and custom psycopg 3.3+ Dumpers."""

import json
import operator
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from functools import lru_cache
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import TypeIs
from uuid import UUID

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, EncodedJsonBytes, Interval, Point, Range
from pgdorm.runtime._primitives import _codecs_oids as oids

_IP_TYPES = (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
_TEXT_OIDS = frozenset(
    {oids.OID_TEXT, oids.OID_VARCHAR, oids.OID_BPCHAR, oids.OID_NAME, oids.OID_CHAR}
)


class _InfBase:
    __slots__ = ("positive",)

    def __init__(self, *, positive: bool) -> None:
        self.positive = positive


class _InfDate(_InfBase):
    __slots__ = ()


class _InfTimestamp(_InfBase):
    __slots__ = ()


class _InfTimestamptz(_InfBase):
    __slots__ = ()


class _InfInterval(_InfBase):
    __slots__ = ()


class _PgU64:
    __slots__ = ("value",)

    def __init__(self, value: int) -> None:
        self.value = value


class _PgXid(_PgU64):
    __slots__ = ()


class _PgXid8(_PgU64):
    __slots__ = ()


class _PgOid8(_PgU64):
    __slots__ = ()


class _TypedText:
    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value


_TEXT_WRAPPERS: dict[int, type[_TypedText]] = {
    oid: type(f"_PgText_{oid}", (_TypedText,), {"__slots__": ()}) for oid in _TEXT_OIDS
}


class _TypedNull:
    __slots__ = ()


_ALL_KNOWN_OIDS: frozenset[int] = frozenset(
    {
        *oids.TYPE_NAME_TO_OID.values(),
        *oids.ARRAY_TO_ELEM_OID.keys(),
        *oids.ARRAY_TO_ELEM_OID.values(),
    }
)
_NULL_WRAPPERS: dict[int, type[_TypedNull]] = {
    oid: type(f"_PgNull_{oid}", (_TypedNull,), {"__slots__": ()}) for oid in _ALL_KNOWN_OIDS
}
_NULL_SINGLETONS: dict[int, _TypedNull] = {oid: cls() for oid, cls in _NULL_WRAPPERS.items()}


class _TypedArray:
    __slots__ = ("items",)

    def __init__(self, items: Sequence[object]) -> None:
        self.items = items


_ARRAY_WRAPPERS: dict[int, type[_TypedArray]] = {
    arr_oid: type(f"_PgArr_{arr_oid}", (_TypedArray,), {"__slots__": ()})
    for arr_oid in oids.ARRAY_TO_ELEM_OID
}


class _PgLsn:
    __slots__ = ("value",)

    def __init__(self, value: int) -> None:
        self.value = value


class _PgTid:
    __slots__ = ("block", "offset")

    def __init__(self, block: int, offset: int) -> None:
        self.block = block
        self.offset = offset


class _RawJsonBytes:
    __slots__ = ("data",)

    def __init__(self, data: bytes) -> None:
        self.data = data


class _RawJsonbBytes:
    __slots__ = ("data",)

    def __init__(self, data: bytes) -> None:
        self.data = data


class _TypedRange:
    __slots__ = ("empty", "lower", "lower_inc", "upper", "upper_inc")

    def __init__(
        self,
        *,
        empty: bool,
        lower: object,
        upper: object,
        lower_inc: bool,
        upper_inc: bool,
    ) -> None:
        self.empty = empty
        self.lower = lower
        self.upper = upper
        self.lower_inc = lower_inc
        self.upper_inc = upper_inc


class _TypedMultirange:
    __slots__ = ("items",)

    def __init__(self, items: tuple[_TypedRange, ...]) -> None:
        self.items = items


class _Int4Range(_TypedRange):
    __slots__ = ()


class _Int8Range(_TypedRange):
    __slots__ = ()


class _NumRange(_TypedRange):
    __slots__ = ()


class _TsRange(_TypedRange):
    __slots__ = ()


class _TstzRange(_TypedRange):
    __slots__ = ()


class _DateRange(_TypedRange):
    __slots__ = ()


class _Int4Multirange(_TypedMultirange):
    __slots__ = ()


class _Int8Multirange(_TypedMultirange):
    __slots__ = ()


class _NumMultirange(_TypedMultirange):
    __slots__ = ()


class _TsMultirange(_TypedMultirange):
    __slots__ = ()


class _TstzMultirange(_TypedMultirange):
    __slots__ = ()


class _DateMultirange(_TypedMultirange):
    __slots__ = ()


_RANGE_WRAPPERS: dict[int, type[_TypedRange]] = {
    oids.OID_INT4RANGE: _Int4Range,
    oids.OID_INT8RANGE: _Int8Range,
    oids.OID_NUMRANGE: _NumRange,
    oids.OID_TSRANGE: _TsRange,
    oids.OID_TSTZRANGE: _TstzRange,
    oids.OID_DATERANGE: _DateRange,
}
_MULTIRANGE_WRAPPERS: dict[int, type[_TypedMultirange]] = {
    oids.OID_INT4MULTIRANGE: _Int4Multirange,
    oids.OID_INT8MULTIRANGE: _Int8Multirange,
    oids.OID_NUMMULTIRANGE: _NumMultirange,
    oids.OID_TSMULTIRANGE: _TsMultirange,
    oids.OID_TSTZMULTIRANGE: _TstzMultirange,
    oids.OID_DATEMULTIRANGE: _DateMultirange,
}


@lru_cache(maxsize=1)
def _psy_wrappers() -> tuple[
    Callable[[int], object],
    Callable[[int], object],
    Callable[[int], object],
    Callable[[int], object],
    Callable[[float], object],
    Callable[[object], object],
    Callable[[object], object],
]:
    from psycopg.types.json import Json, Jsonb  # noqa: PLC0415 — lazy driver import
    from psycopg.types.numeric import Float4, Int2, Int4, Int8, Oid  # noqa: PLC0415

    return (Int2, Int4, Int8, Oid, Float4, Json, Jsonb)


_I16_MIN, _I16_MAX = -(1 << 15), (1 << 15) - 1
_I32_MIN, _I32_MAX = -(1 << 31), (1 << 31) - 1
_I64_MIN, _I64_MAX = -(1 << 63), (1 << 63) - 1
_U16_MAX = (1 << 16) - 1
_U32_MAX = (1 << 32) - 1
_U64_MAX = (1 << 64) - 1


def _check_int_range(n: int, lo: int, hi: int, label: str) -> int:
    if n < lo or n > hi:
        raise OverflowError(f"{label} value {n} out of range [{lo}, {hi}]")
    return n


def _reject_bool_int(val: object, type_name: str) -> int:
    if isinstance(val, bool):
        raise TypeError(f"Expected {type_name}, got boolean {val!r}")
    if isinstance(val, IntEnum):
        return int(val)
    if not isinstance(val, int):
        raise TypeError(f"Expected {type_name}, got {type(val).__name__}")
    return val


def _norm_int2(val: object) -> object:
    n = val if type(val) is int else _reject_bool_int(val, "int2")
    return _psy_wrappers()[0](_check_int_range(n, _I16_MIN, _I16_MAX, "int2"))


def _norm_int4(val: object) -> object:
    n = val if type(val) is int else _reject_bool_int(val, "int4")
    return _psy_wrappers()[1](_check_int_range(n, _I32_MIN, _I32_MAX, "int4"))


def _norm_int8(val: object) -> object:
    n = val if type(val) is int else _reject_bool_int(val, "int8")
    return _psy_wrappers()[2](_check_int_range(n, _I64_MIN, _I64_MAX, "int8"))


def _norm_bool(val: object) -> bool:
    if not isinstance(val, bool):
        raise TypeError(f"Expected bool, got {type(val).__name__}")
    return val


def _norm_text(val: object) -> str:
    if isinstance(val, StrEnum):
        return str(val)
    if isinstance(val, str):
        return val
    raise TypeError(f"Expected str for text, got {type(val).__name__}")


def _norm_bytea(val: object) -> bytes:
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val)
    raise TypeError(f"Expected bytes for bytea, got {type(val).__name__}")


def _norm_float4(val: object) -> object:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Expected float for float4, got {type(val).__name__}")
    return _psy_wrappers()[4](float(val))


def _norm_float8(val: object) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Expected float for float8, got {type(val).__name__}")
    return float(val)


def _norm_numeric(val: object) -> Decimal:
    if isinstance(val, bool) or not isinstance(val, (Decimal, int)):
        raise TypeError(f"Expected Decimal for numeric, got {type(val).__name__}")
    return val if isinstance(val, Decimal) else Decimal(val)


def _norm_u32(val: object) -> object:
    n = _reject_bool_int(val, "unsigned 32-bit integer")
    if n < 0 or n >= (1 << 32):
        msg = "unsigned 32-bit value too small" if n < 0 else "unsigned 32-bit value too large"
        raise OverflowError(msg)
    return _psy_wrappers()[3](n)


def _norm_u64(val: object, *, is_oid8: bool) -> _PgOid8 | _PgXid8:
    n = _reject_bool_int(val, "unsigned 64-bit integer")
    if n < 0 or n >= (1 << 64):
        msg = "unsigned 64-bit value too small" if n < 0 else "unsigned 64-bit value too large"
        raise OverflowError(msg)
    return _PgOid8(n) if is_oid8 else _PgXid8(n)


def _norm_uuid(val: object) -> UUID:
    if isinstance(val, UUID):
        return val
    if isinstance(val, str):
        try:
            return UUID(val)
        except ValueError as exc:
            raise ValueError(f"invalid UUID string: {val!r}") from exc
    raise TypeError(f"Expected UUID or str for uuid, got {type(val).__name__}")


def _norm_date(val: object) -> date | _InfDate:
    if val is PgInfinity.POSITIVE:
        return _InfDate(positive=True)
    if val is PgInfinity.NEGATIVE:
        return _InfDate(positive=False)
    if isinstance(val, datetime) or not isinstance(val, date):
        raise TypeError(f"Expected date, got {type(val).__name__}")
    return val


def _norm_time(val: object) -> time:
    if not isinstance(val, time):
        raise TypeError(f"Expected time, got {type(val).__name__}")
    if val.tzinfo is not None:
        raise TypeError("Expected naive time for PG TIME column")
    return val


def _norm_timestamp(val: object) -> datetime | _InfTimestamp:
    if val is PgInfinity.POSITIVE:
        return _InfTimestamp(positive=True)
    if val is PgInfinity.NEGATIVE:
        return _InfTimestamp(positive=False)
    if not isinstance(val, datetime):
        raise TypeError(f"Expected datetime, got {type(val).__name__}")
    return val.replace(tzinfo=None) if val.tzinfo is not None else val


def _norm_timestamptz(val: object) -> datetime | _InfTimestamptz:
    if val is PgInfinity.POSITIVE:
        return _InfTimestamptz(positive=True)
    if val is PgInfinity.NEGATIVE:
        return _InfTimestamptz(positive=False)
    if not isinstance(val, datetime):
        raise TypeError(f"Expected timezone-aware datetime, got {type(val).__name__}")
    tz = val.tzinfo
    if tz is None or (type(tz) is not timezone and val.utcoffset() is None):
        raise TypeError("Expected timezone-aware datetime for TIMESTAMPTZ")
    return val


def _norm_interval(val: object) -> timedelta | Interval | _InfInterval:
    if val is PgInfinity.POSITIVE:
        return _InfInterval(positive=True)
    if val is PgInfinity.NEGATIVE:
        return _InfInterval(positive=False)
    if isinstance(val, (timedelta, Interval)):
        return val
    raise TypeError(f"Expected timedelta or Interval, got {type(val).__name__}")


def _norm_inet(val: object, *, is_cidr: bool) -> object:
    if isinstance(val, _IP_TYPES):
        return val
    if isinstance(val, str):
        if is_cidr:
            return IPv4Network(val, strict=False) if "." in val else IPv6Network(val, strict=False)
        if "/" in val:
            return IPv4Interface(val) if "." in val else IPv6Interface(val)
        return IPv4Address(val) if "." in val else IPv6Address(val)
    raise TypeError(f"Expected ipaddress object, got {type(val).__name__}")


def _norm_pg_lsn(val: object) -> _PgLsn:
    if isinstance(val, int) and not isinstance(val, bool):
        return _PgLsn(_check_int_range(val, 0, _U64_MAX, "pg_lsn"))
    if isinstance(val, str) and "/" in val:
        hi_s, lo_s = val.split("/", 1)
        try:
            hi, lo = int(hi_s, 16), int(lo_s, 16)
        except ValueError as exc:
            raise ValueError(f"invalid pg_lsn: {val!r}") from exc
        if 0 <= hi <= 0xFFFFFFFF and 0 <= lo <= 0xFFFFFFFF:
            return _PgLsn((hi << 32) | lo)
    raise ValueError(f"invalid pg_lsn: {val!r}")


def _norm_tid(val: object) -> _PgTid:
    if not isinstance(val, tuple):
        raise TypeError("Expected 2-tuple (block, offset) for tid")
    if len(val) != 2:
        raise ValueError("tid tuple must have 2 elements")
    blk = _check_int_range(_reject_bool_int(val[0], "tid block"), 0, _U32_MAX, "tid block")
    off = _check_int_range(_reject_bool_int(val[1], "tid offset"), 0, _U16_MAX, "tid offset")
    return _PgTid(blk, off)


def _norm_point(val: object) -> Point:
    if isinstance(val, Point):
        return val
    if isinstance(val, str):
        parts = val.strip().lstrip("(").rstrip(")").split(",")
        if len(parts) == 2:
            return Point(float(parts[0]), float(parts[1]))
    raise TypeError(f"Expected Point, got {type(val).__name__}")


def _norm_box(val: object) -> Box:
    if isinstance(val, Box):
        return val
    if isinstance(val, str):
        parts = val.replace("(", "").replace(")", "").split(",")
        if len(parts) == 4:
            return Box(
                Point(float(parts[0]), float(parts[1])), Point(float(parts[2]), float(parts[3]))
            )
    raise TypeError(f"Expected Box, got {type(val).__name__}")


def _norm_json(val: object, *, is_jsonb: bool) -> object:
    if isinstance(val, bytes):
        return _RawJsonbBytes(val) if is_jsonb else _RawJsonBytes(val)
    wrappers = _psy_wrappers()
    return wrappers[6](val) if is_jsonb else wrappers[5](val)


def _norm_range(val: object, range_oid: int) -> _TypedRange:
    if not isinstance(val, Range):
        raise TypeError(f"Expected Range, got {type(val).__name__}")
    wrap_cls = _RANGE_WRAPPERS[range_oid]
    if val.empty:
        return wrap_cls(empty=True, lower=None, upper=None, lower_inc=False, upper_inc=False)
    sub_oid = oids.RANGE_TO_SUBTYPE_OID[range_oid]
    lo = None if val.lower is None else normalize_param(val.lower, sub_oid)
    hi = None if val.upper is None else normalize_param(val.upper, sub_oid)
    return wrap_cls(
        empty=False,
        lower=lo,
        upper=hi,
        lower_inc=val.lower_inc,
        upper_inc=val.upper_inc,
    )


def _norm_multirange(val: object, mr_oid: int) -> _TypedMultirange:
    if not isinstance(val, (list, tuple)):
        raise TypeError(f"Expected list or tuple for multirange, got {type(val).__name__}")
    r_oid = oids.MULTIRANGE_TO_RANGE_OID[mr_oid]
    return _MULTIRANGE_WRAPPERS[mr_oid](tuple(_norm_range(item, r_oid) for item in val))


def _norm_xid(val: object) -> _PgXid:
    n = _reject_bool_int(val, "xid")
    if n < 0 or n > 0xFFFFFFFF:
        raise ValueError(f"xid {n} out of uint32 range")
    return _PgXid(n)


def _norm_array_items(val: object, elem_oid: int) -> list[object]:
    if not isinstance(val, (list, tuple)):
        raise TypeError(f"expected list or tuple for array parameter, got {type(val).__name__}")
    nest_types: tuple[type, ...] = (list,) if elem_oid == oids.OID_TID else (list, tuple)
    out: list[object] = []
    for item in val:
        if item is None:
            out.append(None)
        elif isinstance(item, nest_types):
            out.append(_norm_array_items(item, elem_oid))
        else:
            out.append(normalize_param(item, elem_oid))
    return out


def _format_pg_text_array(items: Sequence[object]) -> str:
    parts: list[str] = []
    for item in items:
        if item is None:
            parts.append("NULL")
        elif isinstance(item, (list, tuple)):
            parts.append(_format_pg_text_array(item))
        else:
            raw = item.value if isinstance(item, Enum) else str(item)
            escaped = str(raw).replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'"{escaped}"')
    return "{" + ",".join(parts) + "}"


def _norm_unknown(val: object) -> object:
    if isinstance(val, Enum):
        return str(val.value)
    if isinstance(val, (list, tuple)):
        return _format_pg_text_array(val)
    if isinstance(val, dict):
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return val


_SCALAR_NORMALIZERS: dict[int, Callable[[object], object]] = {
    oids.OID_BOOL: _norm_bool,
    oids.OID_INT2: _norm_int2,
    oids.OID_INT4: _norm_int4,
    oids.OID_INT8: _norm_int8,
    oids.OID_OID: _norm_u32,
    oids.OID_XID: _norm_xid,
    oids.OID_XID8: lambda v: _norm_u64(v, is_oid8=False),
    oids.OID_OID8: lambda v: _norm_u64(v, is_oid8=True),
    oids.OID_FLOAT4: _norm_float4,
    oids.OID_FLOAT8: _norm_float8,
    oids.OID_BYTEA: _norm_bytea,
    oids.OID_NUMERIC: _norm_numeric,
    oids.OID_UUID: _norm_uuid,
    oids.OID_DATE: _norm_date,
    oids.OID_TIME: _norm_time,
    oids.OID_TIMESTAMP: _norm_timestamp,
    oids.OID_TIMESTAMPTZ: _norm_timestamptz,
    oids.OID_INTERVAL: _norm_interval,
    oids.OID_JSON: lambda v: _norm_json(v, is_jsonb=False),
    oids.OID_JSONB: lambda v: _norm_json(v, is_jsonb=True),
    oids.OID_INET: lambda v: _norm_inet(v, is_cidr=False),
    oids.OID_CIDR: lambda v: _norm_inet(v, is_cidr=True),
    oids.OID_PG_LSN: _norm_pg_lsn,
    oids.OID_TID: _norm_tid,
    oids.OID_POINT: _norm_point,
    oids.OID_BOX: _norm_box,
    **{oid: (lambda v, c=cls: c(_norm_text(v))) for oid, cls in _TEXT_WRAPPERS.items()},
}


_ATTR_TZINFO = operator.attrgetter("tzinfo")

_ARRAY_NATIVE_TYPES: dict[int, type[object]] = {
    oids.OID_BOOL: bool,
    oids.OID_FLOAT8: float,
    oids.OID_NUMERIC: Decimal,
    oids.OID_UUID: UUID,
    oids.OID_DATE: date,
    oids.OID_BYTEA: bytes,
    **dict.fromkeys(_TEXT_OIDS, str),
}

_INT_BOUNDS: dict[int, tuple[int, int]] = {
    oids.OID_INT2: (_I16_MIN, _I16_MAX),
    oids.OID_INT4: (_I32_MIN, _I32_MAX),
    oids.OID_INT8: (_I64_MIN, _I64_MAX),
}


def _is_int_or_none_seq(vals: Sequence[object]) -> TypeIs[Sequence[int | None]]:
    return set(map(type, vals)) <= {int, _NONE_TYPE}


def _is_datetime_seq(vals: Sequence[object]) -> TypeIs[Sequence[datetime]]:
    return set(map(type, vals)) == {datetime}


def _is_datetime_or_none_seq(vals: Sequence[object]) -> TypeIs[Sequence[datetime | None]]:
    return set(map(type, vals)) <= {datetime, _NONE_TYPE}


def _fast_int_array(vals: Sequence[object], lo: int, hi: int) -> Sequence[object] | None:
    if _is_int_seq(vals):
        return vals if min(vals) >= lo and max(vals) <= hi else None
    if _is_int_or_none_seq(vals):
        non_null = [x for x in vals if x is not None]
        return vals if (not non_null or (min(non_null) >= lo and max(non_null) <= hi)) else None
    return None


def _all_aware_datetimes(dts: Sequence[datetime]) -> bool:
    tzs = set(map(_ATTR_TZINFO, dts))
    if None in tzs:
        return False
    return set(map(type, tzs)) <= {timezone} or all(x.utcoffset() is not None for x in dts)


def _fast_tz_array(vals: Sequence[object]) -> Sequence[object] | None:
    if _is_datetime_seq(vals):
        return vals if _all_aware_datetimes(vals) else None
    if _is_datetime_or_none_seq(vals):
        return vals if _all_aware_datetimes([x for x in vals if x is not None]) else None
    return None


def _fast_array_seq(val: Sequence[object], elem_oid: int) -> Sequence[object] | None:
    if (native_t := _ARRAY_NATIVE_TYPES.get(elem_oid)) is not None:
        return val if set(map(type, val)) <= {native_t, _NONE_TYPE} else None
    if (bounds := _INT_BOUNDS.get(elem_oid)) is not None:
        return _fast_int_array(val, *bounds)
    if elem_oid == oids.OID_TIMESTAMPTZ:
        return _fast_tz_array(val)
    return None


def _norm_array_param(val: object, oid: int, elem_oid: int) -> _TypedArray:
    if isinstance(val, (list, tuple)):
        if not val:
            return _ARRAY_WRAPPERS[oid](())
        if (fast := _fast_array_seq(val, elem_oid)) is not None:
            return _ARRAY_WRAPPERS[oid](fast)
    return _ARRAY_WRAPPERS[oid](_norm_array_items(val, elem_oid))


def normalize_param(val: object, oid: int) -> object:
    """Validate and adapt a single Python parameter to a psycopg-ready value for `oid`."""
    if val is None:
        return _NULL_SINGLETONS.get(oid)
    fn = _SCALAR_NORMALIZERS.get(oid)
    if fn is not None:
        return fn(val)
    if oid in oids.RANGE_TO_SUBTYPE_OID:
        return _norm_range(val, oid)
    if oid in oids.MULTIRANGE_TO_RANGE_OID:
        return _norm_multirange(val, oid)
    elem_oid = oids.ARRAY_TO_ELEM_OID.get(oid)
    if elem_oid is not None:
        return _norm_array_param(val, oid, elem_oid)
    return _norm_unknown(val)


def normalize_params(
    params: Sequence[object],
    param_oids: Sequence[int],
) -> tuple[object, ...] | None:
    """Normalize a statement's parameter sequence for psycopg execution."""
    if not params:
        return None
    n_oids = len(param_oids)
    return tuple(
        normalize_param(val, param_oids[i] if i < n_oids else 0) for i, val in enumerate(params)
    )


def _copy_norm_text(val: object) -> object:
    return val if type(val) is str else _norm_text(val)


def _copy_norm_bool(val: object) -> object:
    return val if type(val) is bool else _norm_bool(val)


def _copy_norm_float8(val: object) -> object:
    return val if type(val) is float else _norm_float8(val)


_COPY_FAST_NORMS: dict[int, Callable[[object], object]] = {
    oids.OID_BOOL: _copy_norm_bool,
    oids.OID_FLOAT8: _copy_norm_float8,
    oids.OID_INT2: _norm_int2,
    oids.OID_INT4: _norm_int4,
    oids.OID_INT8: _norm_int8,
    **dict.fromkeys(_TEXT_OIDS, _copy_norm_text),
}


def _make_copy_col_norm(oid: int) -> Callable[[object], object]:
    if (fast := _COPY_FAST_NORMS.get(oid)) is not None:
        return fast
    if (scalar := _SCALAR_NORMALIZERS.get(oid)) is not None:
        return scalar
    elem_oid = oids.ARRAY_TO_ELEM_OID.get(oid)
    if elem_oid is not None:
        if elem_oid in _TEXT_OIDS:
            arr_cls = _ARRAY_WRAPPERS[oid]
            return lambda v: (
                arr_cls(v)
                if isinstance(v, list) and all(type(x) is str for x in v)
                else _norm_array_param(v, oid, elem_oid)
            )
        return lambda v: _norm_array_param(v, oid, elem_oid)
    return lambda v: normalize_param(v, oid)


_NONE_TYPE = type(None)

_COPY_INT_SPECS: dict[int, tuple[int, int, int]] = {
    oids.OID_INT2: (0, _I16_MIN, _I16_MAX),
    oids.OID_INT4: (1, _I32_MIN, _I32_MAX),
    oids.OID_INT8: (2, _I64_MIN, _I64_MAX),
}


def _is_int_seq(vals: Sequence[object]) -> TypeIs[Sequence[int]]:
    return set(map(type, vals)) == {int}


def _is_bytes_seq(vals: Sequence[object]) -> TypeIs[Sequence[bytes]]:
    return set(map(type, vals)) <= {bytes, EncodedJsonBytes}


def _fast_int_seq(vals: Sequence[object], idx: int, lo: int, hi: int) -> list[object] | None:
    if not _is_int_seq(vals):
        return None
    if min(vals) >= lo and max(vals) <= hi:
        return list(map(_psy_wrappers()[idx], vals))
    return None


def _norm_copy_col(col_vals: Sequence[object], oid: int) -> Sequence[object]:
    native_t = _ARRAY_NATIVE_TYPES.get(oid)
    if native_t is not None and set(map(type, col_vals)) <= {native_t, _NONE_TYPE}:
        return col_vals
    if oid == oids.OID_JSONB and _is_bytes_seq(col_vals):
        return list(map(_RawJsonbBytes, col_vals))
    if oid == oids.OID_TIMESTAMPTZ and _fast_tz_array(col_vals) is not None:
        return col_vals
    int_spec = _COPY_INT_SPECS.get(oid)
    if int_spec is not None and (fast_ints := _fast_int_seq(col_vals, *int_spec)) is not None:
        return fast_ints
    norm = _make_copy_col_norm(oid)
    return [None if val is None else norm(val) for val in col_vals]


def prepare_copy_columns(
    column_arrays: Sequence[Sequence[object]],
    col_oids: tuple[int, ...],
) -> list[tuple[object, ...]]:
    """Normalize column-oriented COPY batches directly with a single transpose."""
    if len(column_arrays) != len(col_oids):
        raise ValueError(
            f"Expected {len(col_oids)} columns per COPY batch, got {len(column_arrays)}"
        )
    if not column_arrays or not column_arrays[0]:
        return []
    norm_cols = [_norm_copy_col(col, oid) for col, oid in zip(column_arrays, col_oids, strict=True)]
    return list(zip(*norm_cols, strict=True))


def prepare_copy_rows(
    rows: Sequence[tuple[object, ...]],
    col_oids: tuple[int, ...],
) -> list[tuple[object, ...]]:
    """Normalize rows once per column for high-throughput psycopg AsyncCopy.write_row."""
    if not rows:
        return []
    raw_cols = list(zip(*rows, strict=True))
    if len(raw_cols) != len(col_oids):
        raise ValueError(f"Expected {len(col_oids)} columns per COPY row, got {len(raw_cols)}")
    norm_cols = [_norm_copy_col(col, oid) for col, oid in zip(raw_cols, col_oids, strict=True)]
    if all(nc is rc for nc, rc in zip(norm_cols, raw_cols, strict=True)):
        return list(rows)
    return list(zip(*norm_cols, strict=True))
