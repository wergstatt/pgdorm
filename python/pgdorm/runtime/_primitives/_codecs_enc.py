"""PostgreSQL v3 binary & text parameter encoders."""

import json
import struct
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from uuid import UUID

from pgdorm.enums import PgInfinity
from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._codecs_enc_compound import (
    encode_array,
    encode_multirange,
    encode_range,
)

_I16 = struct.Struct("!h")
_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_I64 = struct.Struct("!q")
_U64 = struct.Struct("!Q")
_F32 = struct.Struct("!f")
_F64 = struct.Struct("!d")
_TID = struct.Struct("!IH")
_INTERVAL = struct.Struct("!qii")
_NUM_HDR = struct.Struct("!HhHH")
_ARR_HDR = struct.Struct("!iii")
_ARR_DIM = struct.Struct("!ii")
_POINT = struct.Struct("!dd")
_BOX = struct.Struct("!dddd")

_PG_EPOCH_DATE = date(2000, 1, 1)
_PG_EPOCH_UTC = datetime(2000, 1, 1, 0, 0, 0, tzinfo=UTC)
_PG_EPOCH_NAIVE = _PG_EPOCH_UTC.replace(tzinfo=None)
_PG_DATE_POS_INF = 0x7FFFFFFF
_PG_DATE_NEG_INF = -0x80000000
_PG_TS_POS_INF = 0x7FFFFFFFFFFFFFFF
_PG_TS_NEG_INF = -0x8000000000000000
_PG_IV_POS_INF = _INTERVAL.pack(_PG_TS_POS_INF, _PG_DATE_POS_INF, _PG_DATE_POS_INF)
_PG_IV_NEG_INF = _INTERVAL.pack(_PG_TS_NEG_INF, _PG_DATE_NEG_INF, _PG_DATE_NEG_INF)


def _reject_bool_int(val: object, type_name: str) -> int:
    if isinstance(val, bool):
        raise TypeError(f"Expected {type_name}, got boolean {val!r}")
    if isinstance(val, IntEnum):
        return int(val)
    if not isinstance(val, int):
        raise TypeError(f"Expected {type_name}, got {type(val).__name__}")
    return val


def _encode_bool(val: object) -> bytes:
    if not isinstance(val, bool):
        raise TypeError(f"Expected bool, got {type(val).__name__}")
    return b"\x01" if val else b"\x00"


def _encode_text(val: object) -> bytes:
    if isinstance(val, StrEnum):
        return str(val).encode("utf-8")
    if isinstance(val, str):
        return val.encode("utf-8")
    raise TypeError(f"Expected str for text, got {type(val).__name__}")


def _encode_bytea(val: object) -> bytes:
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val)
    raise TypeError(f"Expected bytes for bytea, got {type(val).__name__}")


def _encode_float4(val: object) -> bytes:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Expected float for float4, got {type(val).__name__}")
    return _F32.pack(float(val))


def _encode_float8(val: object) -> bytes:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Expected float for float8, got {type(val).__name__}")
    return _F64.pack(float(val))


def _decimal_to_base10000(digits: tuple[int, ...], exp: int) -> tuple[list[int], int]:
    dlist = list(digits)
    if exp < 0:
        frac_pad = (-exp) % 4
        if frac_pad:
            dlist.extend([0] * (4 - frac_pad))
            exp -= 4 - frac_pad
    elif exp > 0:
        dlist.extend([0] * exp)
        exp = 0
    frac_groups = (-exp) // 4
    rem = len(dlist) % 4
    if rem:
        dlist = [0] * (4 - rem) + dlist
    groups = [
        dlist[i] * 1000 + dlist[i + 1] * 100 + dlist[i + 2] * 10 + dlist[i + 3]
        for i in range(0, len(dlist), 4)
    ]
    weight = len(groups) - frac_groups - 1
    while groups and groups[0] == 0:
        groups.pop(0)
        weight -= 1
    while groups and groups[-1] == 0:
        groups.pop()
    return groups, weight


def _encode_numeric(val: object) -> bytes:
    if isinstance(val, bool) or not isinstance(val, (Decimal, int)):
        raise TypeError(f"Expected Decimal for numeric, got {type(val).__name__}")
    dec = val if isinstance(val, Decimal) else Decimal(val)
    if dec.is_nan():
        return _NUM_HDR.pack(0, 0, 0xC000, 0)
    if dec.is_infinite():
        return _NUM_HDR.pack(0, 0, 0xF000 if dec.is_signed() else 0xD000, 0)
    tup = dec.as_tuple()
    sign = 0x4000 if tup.sign else 0x0000
    exp = tup.exponent
    assert isinstance(exp, int)
    dscale = max(0, -exp)
    groups, weight = _decimal_to_base10000(tup.digits, exp)
    if not groups:
        return _NUM_HDR.pack(0, 0, 0x0000, dscale)
    return _NUM_HDR.pack(len(groups), weight, sign, dscale) + struct.pack(
        f"!{len(groups)}H", *groups
    )


def _encode_date(val: object) -> bytes:
    if val is PgInfinity.POSITIVE:
        return _I32.pack(_PG_DATE_POS_INF)
    if val is PgInfinity.NEGATIVE:
        return _I32.pack(_PG_DATE_NEG_INF)
    if isinstance(val, datetime) or not isinstance(val, date):
        raise TypeError(f"Expected date, got {type(val).__name__}")
    return _I32.pack((val - _PG_EPOCH_DATE).days)


def _encode_time(val: object) -> bytes:
    if not isinstance(val, time):
        raise TypeError(f"Expected time, got {type(val).__name__}")
    if val.tzinfo is not None:
        raise TypeError("Expected naive time for PG TIME column")
    us = ((val.hour * 3600 + val.minute * 60 + val.second) * 1_000_000) + val.microsecond
    return _I64.pack(us)


def _encode_timestamp(val: object) -> bytes:
    if val is PgInfinity.POSITIVE:
        return _I64.pack(_PG_TS_POS_INF)
    if val is PgInfinity.NEGATIVE:
        return _I64.pack(_PG_TS_NEG_INF)
    if not isinstance(val, datetime):
        raise TypeError(f"Expected datetime, got {type(val).__name__}")
    if val.tzinfo is not None:
        val = val.replace(tzinfo=None)
    delta = val - _PG_EPOCH_NAIVE
    return _I64.pack((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds)


def _encode_timestamptz(val: object) -> bytes:
    if val is PgInfinity.POSITIVE:
        return _I64.pack(_PG_TS_POS_INF)
    if val is PgInfinity.NEGATIVE:
        return _I64.pack(_PG_TS_NEG_INF)
    if not isinstance(val, datetime):
        raise TypeError(f"Expected timezone-aware datetime, got {type(val).__name__}")
    if val.tzinfo is None:
        raise TypeError("Expected timezone-aware datetime for TIMESTAMPTZ")
    delta = val.astimezone(UTC) - _PG_EPOCH_UTC
    return _I64.pack((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds)


def _encode_interval(val: object) -> bytes:
    if val is PgInfinity.POSITIVE:
        return _PG_IV_POS_INF
    if val is PgInfinity.NEGATIVE:
        return _PG_IV_NEG_INF
    if isinstance(val, timedelta):
        return _INTERVAL.pack(val.seconds * 1_000_000 + val.microseconds, val.days, 0)
    months = getattr(val, "months", None)
    days = getattr(val, "days", None)
    microseconds = getattr(val, "microseconds", None)
    if isinstance(months, int) and isinstance(days, int) and isinstance(microseconds, int):
        return _INTERVAL.pack(microseconds, days, months)
    raise TypeError(f"Expected timedelta or Interval, got {type(val).__name__}")


def _encode_uuid(val: object) -> bytes:
    if isinstance(val, UUID):
        return val.bytes
    if isinstance(val, str):
        try:
            return UUID(val).bytes
        except ValueError as exc:
            raise ValueError(f"invalid UUID string: {val!r}") from exc
    raise TypeError(f"Expected UUID or str for uuid, got {type(val).__name__}")


def _parse_ip_str(val: str, *, is_cidr: bool) -> object:
    if is_cidr:
        return IPv4Network(val, strict=False) if "." in val else IPv6Network(val, strict=False)
    if "/" in val:
        return IPv4Interface(val) if "." in val else IPv6Interface(val)
    return IPv4Address(val) if "." in val else IPv6Address(val)


def _encode_inet(val: object, *, is_cidr: bool) -> bytes:
    if isinstance(val, str):
        val = _parse_ip_str(val, is_cidr=is_cidr)
    flag = 1 if is_cidr else 0
    if isinstance(val, IPv4Interface):
        return bytes((2, val.network.prefixlen, flag, 4)) + val.packed
    if isinstance(val, IPv6Interface):
        return bytes((3, val.network.prefixlen, flag, 16)) + val.packed
    if isinstance(val, IPv4Address):
        return bytes((2, 32, flag, 4)) + val.packed
    if isinstance(val, IPv6Address):
        return bytes((3, 128, flag, 16)) + val.packed
    if isinstance(val, IPv4Network):
        return bytes((2, val.prefixlen, flag, 4)) + val.network_address.packed
    if isinstance(val, IPv6Network):
        return bytes((3, val.prefixlen, flag, 16)) + val.network_address.packed
    raise TypeError(f"Expected ipaddress object, got {type(val).__name__}")


def _encode_pg_lsn(val: object) -> bytes:
    if isinstance(val, int) and not isinstance(val, bool):
        return _U64.pack(val)
    if isinstance(val, str) and "/" in val:
        hi_s, lo_s = val.split("/", 1)
        try:
            hi, lo = int(hi_s, 16), int(lo_s, 16)
        except ValueError as exc:
            raise ValueError(f"invalid pg_lsn: {val!r}") from exc
        if 0 <= hi <= 0xFFFFFFFF and 0 <= lo <= 0xFFFFFFFF:
            return _U64.pack((hi << 32) | lo)
    raise ValueError(f"invalid pg_lsn: {val!r}")


def _encode_tid(val: object) -> bytes:
    if not isinstance(val, tuple):
        raise TypeError("Expected 2-tuple (block, offset) for tid")
    if len(val) != 2:
        raise ValueError("tid tuple must have 2 elements")
    return _TID.pack(_reject_bool_int(val[0], "tid block"), _reject_bool_int(val[1], "tid offset"))


def _encode_json_bytes(val: object) -> bytes:
    if isinstance(val, bytes):
        return val
    return json.dumps(val, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _encode_jsonb(val: object) -> bytes:
    return b"\x01" + _encode_json_bytes(val)


def _encode_point(val: object) -> bytes:
    x = getattr(val, "x", None)
    y = getattr(val, "y", None)
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return _POINT.pack(float(x), float(y))
    if isinstance(val, str):
        parts = val.strip().lstrip("(").rstrip(")").split(",")
        if len(parts) == 2:
            return _POINT.pack(float(parts[0]), float(parts[1]))
    raise TypeError(f"Expected Point, got {type(val).__name__}")


def _encode_box(val: object) -> bytes:
    hi = getattr(val, "high", None)
    lo = getattr(val, "low", None)
    if hi is not None and lo is not None:
        return _BOX.pack(float(hi.x), float(hi.y), float(lo.x), float(lo.y))
    if isinstance(val, str):
        cleaned = val.replace("(", "").replace(")", "")
        parts = cleaned.split(",")
        if len(parts) == 4:
            return _BOX.pack(float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3]))
    raise TypeError(f"Expected Box, got {type(val).__name__}")


def _encode_u32(val: object) -> bytes:
    n = _reject_bool_int(val, "unsigned 32-bit integer")
    if n < 0 or n >= (1 << 32):
        msg = "unsigned 32-bit value too small" if n < 0 else "unsigned 32-bit value too large"
        raise OverflowError(msg)
    return _U32.pack(n)


def _encode_u64(val: object) -> bytes:
    n = _reject_bool_int(val, "unsigned 64-bit integer")
    if n < 0 or n >= (1 << 64):
        msg = "unsigned 64-bit value too small" if n < 0 else "unsigned 64-bit value too large"
        raise OverflowError(msg)
    return _U64.pack(n)


type _BinEncoder = Callable[[object], bytes]

_SCALAR_ENCODERS: dict[int, _BinEncoder] = {
    oids.OID_BOOL: _encode_bool,
    oids.OID_INT2: lambda v: _I16.pack(_reject_bool_int(v, "int2")),
    oids.OID_INT4: lambda v: _I32.pack(_reject_bool_int(v, "int4")),
    oids.OID_INT8: lambda v: _I64.pack(_reject_bool_int(v, "int8")),
    oids.OID_OID: _encode_u32,
    oids.OID_XID: _encode_u32,
    oids.OID_XID8: _encode_u64,
    oids.OID_OID8: _encode_u64,
    oids.OID_TEXT: _encode_text,
    oids.OID_VARCHAR: _encode_text,
    oids.OID_BPCHAR: _encode_text,
    oids.OID_NAME: _encode_text,
    oids.OID_CHAR: _encode_text,
    oids.OID_FLOAT4: _encode_float4,
    oids.OID_FLOAT8: _encode_float8,
    oids.OID_BYTEA: _encode_bytea,
    oids.OID_NUMERIC: _encode_numeric,
    oids.OID_UUID: _encode_uuid,
    oids.OID_DATE: _encode_date,
    oids.OID_TIME: _encode_time,
    oids.OID_TIMESTAMP: _encode_timestamp,
    oids.OID_TIMESTAMPTZ: _encode_timestamptz,
    oids.OID_INTERVAL: _encode_interval,
    oids.OID_JSON: _encode_json_bytes,
    oids.OID_JSONB: _encode_jsonb,
    oids.OID_INET: lambda v: _encode_inet(v, is_cidr=False),
    oids.OID_CIDR: lambda v: _encode_inet(v, is_cidr=True),
    oids.OID_PG_LSN: _encode_pg_lsn,
    oids.OID_TID: _encode_tid,
    oids.OID_POINT: _encode_point,
    oids.OID_BOX: _encode_box,
}


def _format_pg_text_array(items: list[object] | tuple[object, ...]) -> str:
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


def encode_text_param(val: object) -> bytes | None:
    """Fallback UTF-8 text format encoder for custom types, enums, and domains."""
    if val is None:
        return None
    if isinstance(val, bool):
        return b"t" if val else b"f"
    if isinstance(val, bytes):
        return b"\\x" + val.hex().encode("ascii")
    if isinstance(val, dict):
        raw = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    elif isinstance(val, (list, tuple)):
        raw = _format_pg_text_array(val)
    elif isinstance(val, Enum):
        raw = str(val.value)
    else:
        raw = str(val)
    return raw.encode("utf-8")


def encode_binary_param(val: object, oid: int) -> bytes | None:
    """Encode a Python value into PostgreSQL v3 binary format for `oid`."""
    if val is None:
        return None
    enc = _SCALAR_ENCODERS.get(oid)
    if enc is not None:
        return enc(val)
    if oid in oids.RANGE_TO_SUBTYPE_OID:
        return encode_range(val, oids.RANGE_TO_SUBTYPE_OID[oid], encode_binary_param)
    if oid in oids.MULTIRANGE_TO_RANGE_OID:
        return encode_multirange(val, oids.MULTIRANGE_TO_RANGE_OID[oid], encode_binary_param)
    if oid in oids.ARRAY_TO_ELEM_OID:
        return encode_array(val, oids.ARRAY_TO_ELEM_OID[oid], encode_binary_param)
    return encode_text_param(val)


_BASE_BINARY_ENCODABLE_OIDS: frozenset[int] = (
    frozenset(_SCALAR_ENCODERS)
    | frozenset(oids.RANGE_TO_SUBTYPE_OID)
    | frozenset(oids.MULTIRANGE_TO_RANGE_OID)
)
_BINARY_ENCODABLE_OIDS: frozenset[int] = _BASE_BINARY_ENCODABLE_OIDS | frozenset(
    arr_oid
    for arr_oid, elem_oid in oids.ARRAY_TO_ELEM_OID.items()
    if elem_oid in _BASE_BINARY_ENCODABLE_OIDS
)


def encode_param(val: object, oid: int) -> tuple[bytes | None, int]:
    """Encode a parameter returning `(payload_bytes_or_None, format_code)` (1=binary, 0=text)."""
    if val is None:
        return None, 1 if oid in _BINARY_ENCODABLE_OIDS else 0
    if oid in _BINARY_ENCODABLE_OIDS:
        return encode_binary_param(val, oid), 1
    return encode_text_param(val), 0
