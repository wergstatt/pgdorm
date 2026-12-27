"""Fast PostgreSQL v3 binary & text DataRow column decoders."""

import json
import struct
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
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
from pgdorm.runtime._primitives._codecs_dec_text import decode_text_value

_I16 = struct.Struct("!h")
_U16 = struct.Struct("!H")
_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_I64 = struct.Struct("!q")
_U64 = struct.Struct("!Q")
_F32 = struct.Struct("!f")
_F64 = struct.Struct("!d")
_TID = struct.Struct("!IH")
_INTERVAL = struct.Struct("!qii")
_NUM_HDR = struct.Struct("!HhHH")
_NUM_UNPACK = tuple(struct.Struct(f"!{i}H").unpack_from for i in range(16))
_POW10 = (1, 10, 100, 1000)
_DEC_FAST_LIMIT = 10**27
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
_WEIGHT_LABELS = ("D", "C", "B", "A")


class _ModelCtors:
    __slots__ = ("box", "interval", "point", "range")

    def __init__(self) -> None:
        self.range: Callable[..., object] | None = None
        self.interval: Callable[..., object] | None = None
        self.point: Callable[..., object] | None = None
        self.box: Callable[..., object] | None = None


_CTORS = _ModelCtors()


def register_model_value_ctors(
    *,
    range_ctor: Callable[..., object],
    interval_ctor: Callable[..., object],
    point_ctor: Callable[..., object],
    box_ctor: Callable[..., object],
) -> None:
    _CTORS.range = range_ctor
    _CTORS.interval = interval_ctor
    _CTORS.point = point_ctor
    _CTORS.box = box_ctor


type _Buf = bytes | memoryview


def _decode_special_numeric(sign: int) -> Decimal:
    if sign == 0xC000:
        return Decimal("NaN")
    return Decimal("-Infinity") if sign == 0xF000 else Decimal("Infinity")


def _decode_numeric(buf: _Buf, off: int, _length: int) -> Decimal:
    ndigits, weight, sign, dscale = _NUM_HDR.unpack_from(buf, off)
    if sign > 0x4000:
        return _decode_special_numeric(sign)
    if ndigits == 0:
        return Decimal(0) if dscale == 0 else Decimal(f"0.{'0' * dscale}")
    parts = (
        _NUM_UNPACK[ndigits](buf, off + 8)
        if ndigits < 16
        else struct.unpack_from(f"!{ndigits}H", buf, off + 8)
    )
    acc = 0
    for d in parts:
        acc = acc * 10000 + d
    exp = (weight - ndigits + 1) * 4
    if dscale > 0 and -exp != dscale:
        if -exp > dscale:
            acc //= _POW10[-exp - dscale]
        else:
            acc *= 10 ** (dscale + exp)
        exp = -dscale
    if sign == 0x4000:
        acc = -acc
    return Decimal(acc).scaleb(exp) if abs(acc) < _DEC_FAST_LIMIT else Decimal(f"{acc}e{exp}")


def format_pg_date_days_iso(days: int) -> str:
    """Format PG binary DATE days-since-2000-01-01 as PostgreSQL ISO string (supports BC/far AD)."""
    if days == _PG_DATE_POS_INF:
        return "infinity"
    if days == _PG_DATE_NEG_INF:
        return "-infinity"
    # Howard Hinnant's civil-from-days algorithm (Python // already floors toward -inf).
    z = days + 10957 + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    if m <= 2:
        y += 1
    if y <= 0:
        return f"{1 - y:04d}-{m:02d}-{d:02d} BC"
    return f"{y:04d}-{m:02d}-{d:02d}"


def format_pg_time_us_iso(us: int) -> str:
    """Format PG binary TIME microseconds as PostgreSQL ISO string (supports 24:00:00)."""
    if us == 86_400_000_000:
        return "24:00:00.000000"
    total_sec, micro = divmod(us, 1_000_000)
    total_min, sec = divmod(total_sec, 60)
    hour, minute = divmod(total_min, 60)
    base = f"{hour:02d}:{minute:02d}:{sec:02d}"
    return base if micro == 0 else f"{base}.{micro:06d}".rstrip("0")


def _decode_date(buf: _Buf, off: int, _length: int) -> date | PgInfinity:
    (days,) = _I32.unpack_from(buf, off)
    if days == _PG_DATE_POS_INF:
        return PgInfinity.POSITIVE
    if days == _PG_DATE_NEG_INF:
        return PgInfinity.NEGATIVE
    try:
        return _PG_EPOCH_DATE + timedelta(days=days)
    except OverflowError as exc:
        raise ValueError(f"PostgreSQL date (days={days}) is out of Python date range") from exc


def _decode_time(buf: _Buf, off: int, _length: int) -> time:
    (us,) = _I64.unpack_from(buf, off)
    if us < 0 or us >= 86_400_000_000:
        raise ValueError(f"PostgreSQL time ({us}us) is out of Python time range")
    total_sec, micro = divmod(us, 1_000_000)
    total_min, sec = divmod(total_sec, 60)
    hour, minute = divmod(total_min, 60)
    return time(hour, minute, sec, micro)


def _decode_timestamp(buf: _Buf, off: int, _length: int) -> datetime | PgInfinity:
    (us,) = _I64.unpack_from(buf, off)
    if us == _PG_TS_POS_INF:
        return PgInfinity.POSITIVE
    if us == _PG_TS_NEG_INF:
        return PgInfinity.NEGATIVE
    return _PG_EPOCH_NAIVE + timedelta(microseconds=us)


def _decode_timestamptz(buf: _Buf, off: int, _length: int) -> datetime | PgInfinity:
    (us,) = _I64.unpack_from(buf, off)
    if us == _PG_TS_POS_INF:
        return PgInfinity.POSITIVE
    if us == _PG_TS_NEG_INF:
        return PgInfinity.NEGATIVE
    return _PG_EPOCH_UTC + timedelta(microseconds=us)


def _decode_interval(buf: _Buf, off: int, _length: int) -> object:
    us, days, months = _INTERVAL.unpack_from(buf, off)
    if us == _PG_TS_POS_INF and days == _PG_DATE_POS_INF and months == _PG_DATE_POS_INF:
        return PgInfinity.POSITIVE
    if us == _PG_TS_NEG_INF and days == _PG_DATE_NEG_INF and months == _PG_DATE_NEG_INF:
        return PgInfinity.NEGATIVE
    if months == 0:
        return timedelta(days=days, microseconds=us)
    if _CTORS.interval is not None:
        return _CTORS.interval(months=months, days=days, microseconds=us)
    return timedelta(days=days + months * 30, microseconds=us)


def _decode_inet(buf: _Buf, off: int, _length: int) -> object:
    family, bits, is_cidr, addr_len = buf[off], buf[off + 1], buf[off + 2], buf[off + 3]
    addr_bytes = bytes(buf[off + 4 : off + 4 + addr_len])
    if family == 2:
        if is_cidr:
            return IPv4Network((addr_bytes, bits), strict=False)
        return IPv4Address(addr_bytes) if bits == 32 else IPv4Interface((addr_bytes, bits))
    if is_cidr:
        return IPv6Network((addr_bytes, bits), strict=False)
    return IPv6Address(addr_bytes) if bits == 128 else IPv6Interface((addr_bytes, bits))


def _decode_macaddr(buf: _Buf, off: int, length: int) -> str:
    return ":".join(f"{buf[off + i]:02x}" for i in range(length))


def _decode_tsvector(buf: _Buf, off: int, length: int) -> str:
    raw = bytes(buf[off : off + length])
    (num_lexemes,) = _U32.unpack_from(raw, 0)
    rpos = 4
    tokens: list[str] = []
    for _ in range(num_lexemes):
        nul = raw.index(0, rpos)
        lexeme = raw[rpos:nul].decode("utf-8").replace("'", "''")
        rpos = nul + 1
        (npos,) = _U16.unpack_from(raw, rpos)
        rpos += 2
        if npos == 0:
            tokens.append(f"'{lexeme}'")
        else:
            entries = struct.unpack_from(f"!{npos}H", raw, rpos)
            rpos += npos * 2
            pos_strs = [
                f"{e & 0x3FFF}{_WEIGHT_LABELS[(e >> 14) & 3]}"
                if ((e >> 14) & 3) != 0
                else str(e & 0x3FFF)
                for e in entries
            ]
            tokens.append(f"'{lexeme}':{','.join(pos_strs)}")
    return " ".join(tokens)


def _decode_pg_lsn(buf: _Buf, off: int, _length: int) -> str:
    (val,) = _U64.unpack_from(buf, off)
    return f"{(val >> 32):X}/{(val & 0xFFFFFFFF):X}"


def _decode_range(buf: _Buf, off: int, _length: int, subtype_oid: int) -> object:
    flags = buf[off]
    ctor = _CTORS.range
    if flags & 0x01:
        return ctor(empty=True, lower_inc=False, upper_inc=False) if ctor else (None, None, True)
    pos = off + 1
    lower: object = None
    upper: object = None
    if not (flags & 0x08):
        (llen,) = _I32.unpack_from(buf, pos)
        pos += 4
        lower = decode_binary_value(buf, pos, llen, subtype_oid)
        pos += llen
    if not (flags & 0x10):
        (ulen,) = _I32.unpack_from(buf, pos)
        pos += 4
        upper = decode_binary_value(buf, pos, ulen, subtype_oid)
    lower_inc, upper_inc = bool(flags & 0x02), bool(flags & 0x04)
    if ctor is not None:
        return ctor(lower=lower, upper=upper, lower_inc=lower_inc, upper_inc=upper_inc)
    return (lower, upper, lower_inc, upper_inc, False)


def _decode_multirange(buf: _Buf, off: int, _length: int, range_oid: int) -> list[object]:
    subtype_oid = oids.RANGE_TO_SUBTYPE_OID[range_oid]
    (count,) = _U32.unpack_from(buf, off)
    pos = off + 4
    out: list[object] = []
    for _ in range(count):
        (rlen,) = _I32.unpack_from(buf, pos)
        pos += 4
        out.append(_decode_range(buf, pos, rlen, subtype_oid))
        pos += rlen
    return out


def _nest_array(flat: list[object], dims: list[int]) -> list[object]:
    if len(dims) == 1:
        return flat
    stride = 1
    for d in dims[1:]:
        stride *= d
    return [_nest_array(flat[i * stride : (i + 1) * stride], dims[1:]) for i in range(dims[0])]


def _decode_array(buf: _Buf, off: int, _length: int) -> list[object]:
    ndim, _has_null, elem_oid = _ARR_HDR.unpack_from(buf, off)
    if ndim == 0:
        return []
    pos = off + 12
    dims: list[int] = []
    total = 1
    for _ in range(ndim):
        dim_len, _lbound = _ARR_DIM.unpack_from(buf, pos)
        pos += 8
        dims.append(dim_len)
        total *= dim_len
    dec = get_binary_decoder(elem_oid)
    flat: list[object] = []
    for _ in range(total):
        (elen,) = _I32.unpack_from(buf, pos)
        pos += 4
        if elen < 0:
            flat.append(None)
        else:
            flat.append(dec(buf, pos, elen))
            pos += elen
    return _nest_array(flat, dims)


def _decode_record(buf: _Buf, off: int, _length: int) -> tuple[object, ...]:
    (ncols,) = _I32.unpack_from(buf, off)
    pos = off + 4
    vals: list[object] = []
    for _ in range(ncols):
        (col_oid,) = _U32.unpack_from(buf, pos)
        (col_len,) = _I32.unpack_from(buf, pos + 4)
        pos += 8
        if col_len < 0:
            vals.append(None)
        else:
            vals.append(decode_binary_value(buf, pos, col_len, col_oid))
            pos += col_len
    return tuple(vals)


def _decode_point(buf: _Buf, off: int, _length: int) -> object:
    x, y = _POINT.unpack_from(buf, off)
    return _CTORS.point(x, y) if _CTORS.point is not None else (x, y)


def _decode_box(buf: _Buf, off: int, _length: int) -> object:
    x1, y1, x2, y2 = _BOX.unpack_from(buf, off)
    if _CTORS.box is not None and _CTORS.point is not None:
        return _CTORS.box(_CTORS.point(x1, y1), _CTORS.point(x2, y2))
    return ((x1, y1), (x2, y2))


def _decode_text(buf: _Buf, off: int, length: int) -> str:
    return bytes(buf[off : off + length]).decode("utf-8")


type _BinDecoder = Callable[[_Buf, int, int], object]

_SCALAR_DECODERS: dict[int, _BinDecoder] = {
    oids.OID_BOOL: lambda b, o, _l: b[o] != 0,
    oids.OID_BYTEA: lambda b, o, ln: bytes(b[o : o + ln]),
    oids.OID_CHAR: _decode_text,
    oids.OID_NAME: _decode_text,
    oids.OID_INT2: lambda b, o, _l: _I16.unpack_from(b, o)[0],
    oids.OID_INT2VECTOR: _decode_array,
    oids.OID_INT4: lambda b, o, _l: _I32.unpack_from(b, o)[0],
    oids.OID_INT8: lambda b, o, _l: _I64.unpack_from(b, o)[0],
    oids.OID_REGPROC: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_OID: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_XID: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_CID: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_OIDVECTOR: _decode_array,
    oids.OID_REGPROCEDURE: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_REGOPER: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_REGOPERATOR: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_REGCLASS: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_REGTYPE: lambda b, o, _l: _U32.unpack_from(b, o)[0],
    oids.OID_XID8: lambda b, o, _l: _U64.unpack_from(b, o)[0],
    oids.OID_OID8: lambda b, o, _l: _U64.unpack_from(b, o)[0],
    oids.OID_TID: lambda b, o, _l: _TID.unpack_from(b, o),
    oids.OID_FLOAT4: lambda b, o, _l: _F32.unpack_from(b, o)[0],
    oids.OID_FLOAT8: lambda b, o, _l: _F64.unpack_from(b, o)[0],
    oids.OID_TEXT: _decode_text,
    oids.OID_VARCHAR: _decode_text,
    oids.OID_BPCHAR: _decode_text,
    oids.OID_NUMERIC: _decode_numeric,
    oids.OID_DATE: _decode_date,
    oids.OID_TIME: _decode_time,
    oids.OID_TIMESTAMP: _decode_timestamp,
    oids.OID_TIMESTAMPTZ: _decode_timestamptz,
    oids.OID_INTERVAL: _decode_interval,
    oids.OID_UUID: lambda b, o, _l: UUID(bytes=bytes(b[o : o + 16])),
    oids.OID_JSON: lambda b, o, ln: json.loads(bytes(b[o : o + ln])),
    oids.OID_JSONB: lambda b, o, ln: json.loads(bytes(b[o + 1 : o + ln])),
    oids.OID_INET: _decode_inet,
    oids.OID_CIDR: _decode_inet,
    oids.OID_MACADDR: _decode_macaddr,
    oids.OID_MACADDR8: _decode_macaddr,
    oids.OID_POINT: _decode_point,
    oids.OID_BOX: _decode_box,
    oids.OID_PG_LSN: _decode_pg_lsn,
    oids.OID_TSVECTOR: _decode_tsvector,
    oids.OID_RECORD: _decode_record,
}


def _make_range_decoder(subtype_oid: int) -> _BinDecoder:
    return lambda b, o, ln: _decode_range(b, o, ln, subtype_oid)


def _make_multirange_decoder(range_oid: int) -> _BinDecoder:
    return lambda b, o, ln: _decode_multirange(b, o, ln, range_oid)


for _r_oid, _sub_oid in oids.RANGE_TO_SUBTYPE_OID.items():
    _SCALAR_DECODERS[_r_oid] = _make_range_decoder(_sub_oid)
for _mr_oid, _r_oid in oids.MULTIRANGE_TO_RANGE_OID.items():
    _SCALAR_DECODERS[_mr_oid] = _make_multirange_decoder(_r_oid)
for _arr_oid in oids.ARRAY_TO_ELEM_OID:
    _SCALAR_DECODERS[_arr_oid] = _decode_array


def get_binary_decoder(oid: int) -> _BinDecoder:
    return _SCALAR_DECODERS.get(oid, _decode_text)


def decode_binary_value(buf: _Buf, off: int, length: int, oid: int) -> object:
    return get_binary_decoder(oid)(buf, off, length)


def decode_data_row(
    raw_row: bytes,
    col_oids: tuple[int, ...],
    col_formats: tuple[int, ...],
) -> tuple[object, ...]:
    """Decode a single PG DataRow payload into a Python tuple."""
    mv = memoryview(raw_row)
    pos = 2
    vals: list[object] = []
    unpack_i32 = _I32.unpack_from
    for oid, fmt in zip(col_oids, col_formats, strict=True):
        (flen,) = unpack_i32(mv, pos)
        pos += 4
        if flen < 0:
            vals.append(None)
        elif fmt == 1:
            vals.append(get_binary_decoder(oid)(mv, pos, flen))
            pos += flen
        else:
            vals.append(decode_text_value(mv, pos, flen, oid))
            pos += flen
    mv.release()
    return tuple(vals)
