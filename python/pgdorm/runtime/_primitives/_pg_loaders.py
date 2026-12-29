"""Custom psycopg 3.3+ Loader overrides preserving lossless PG 18/19 semantics."""

import re
import struct
from collections.abc import Buffer, Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range
from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._pg_text_parse import (
    decode_pg_range_text,
    parse_pg_date_text,
    parse_pg_interval_text,
    parse_pg_time_text,
    parse_pg_timestamp_text,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_I32 = struct.Struct("!i")
_REC_COL = struct.Struct("!Ii")
_U16 = struct.Struct("!H")
_U32 = struct.Struct("!I")
_I64 = struct.Struct("!q")
_U64 = struct.Struct("!Q")
_TID = struct.Struct("!IH")
_INTERVAL = struct.Struct("!qii")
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
_RAW_TEXT_OIDS = (oids.OID_POINT_ARRAY, oids.OID_BOX_ARRAY)
_MULTIRANGE_ELEM_RE = re.compile(r'(?:\[|\()(?:[^"\[\]()\\]|"(?:\\.|""|[^"\\])*")*(?:\]|\))')


def format_pg_date_days_iso(days: int) -> str:
    """Format PG binary DATE days-since-2000-01-01 as PostgreSQL ISO string (supports BC/far AD)."""
    if days == _PG_DATE_POS_INF:
        return "infinity"
    if days == _PG_DATE_NEG_INF:
        return "-infinity"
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


def decode_pg_date_bin(data: Buffer) -> date | PgInfinity:
    (days,) = _I32.unpack_from(data, 0)
    if days == _PG_DATE_POS_INF:
        return PgInfinity.POSITIVE
    if days == _PG_DATE_NEG_INF:
        return PgInfinity.NEGATIVE
    try:
        return _PG_EPOCH_DATE + timedelta(days=days)
    except OverflowError as exc:
        raise ValueError(f"PostgreSQL date (days={days}) is out of Python date range") from exc


def decode_pg_time_bin(data: Buffer) -> time:
    (us,) = _I64.unpack_from(data, 0)
    if us < 0 or us >= 86_400_000_000:
        raise ValueError(f"PostgreSQL time ({us}us) is out of Python time range")
    total_sec, micro = divmod(us, 1_000_000)
    total_min, sec = divmod(total_sec, 60)
    hour, minute = divmod(total_min, 60)
    return time(hour, minute, sec, micro)


def decode_pg_timestamp_bin(data: Buffer, *, utc: bool) -> datetime | PgInfinity:
    (us,) = _I64.unpack_from(data, 0)
    if us == _PG_TS_POS_INF:
        return PgInfinity.POSITIVE
    if us == _PG_TS_NEG_INF:
        return PgInfinity.NEGATIVE
    return (_PG_EPOCH_UTC if utc else _PG_EPOCH_NAIVE) + timedelta(microseconds=us)


def decode_pg_interval_bin(data: Buffer) -> timedelta | Interval | PgInfinity:
    us, days, months = _INTERVAL.unpack_from(data, 0)
    if us == _PG_TS_POS_INF and days == _PG_DATE_POS_INF and months == _PG_DATE_POS_INF:
        return PgInfinity.POSITIVE
    if us == _PG_TS_NEG_INF and days == _PG_DATE_NEG_INF and months == _PG_DATE_NEG_INF:
        return PgInfinity.NEGATIVE
    if months == 0:
        return timedelta(days=days, microseconds=us)
    return Interval(months=months, days=days, microseconds=us)


def decode_pg_tsvector_bin(data: Buffer) -> str:
    raw = bytes(data)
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


def _decode_point_bin(data: Buffer) -> Point:
    x, y = _POINT.unpack_from(data, 0)
    return Point(x, y)


def _decode_box_bin(data: Buffer) -> Box:
    x1, y1, x2, y2 = _BOX.unpack_from(data, 0)
    return Box(Point(x1, y1), Point(x2, y2))


def _decode_tid_bin(data: Buffer) -> tuple[int, int]:
    blk, off = _TID.unpack_from(data, 0)
    return (int(blk), int(off))


def _decode_pg_lsn_bin(data: Buffer) -> str:
    (val,) = _U64.unpack_from(data, 0)
    return f"{(val >> 32):X}/{(val & 0xFFFFFFFF):X}"


def _decode_u32_bin(data: Buffer) -> int:
    (val,) = _U32.unpack_from(data, 0)
    return int(val)


def _decode_xid8_bin(data: Buffer) -> int:
    (val,) = _U64.unpack_from(data, 0)
    return int(val)


def _decode_macaddr_bin(data: Buffer) -> str:
    return ":".join(f"{b:02x}" for b in bytes(data))


def _decode_utf8_buf(data: memoryview) -> str:
    return bytes(data).decode("utf-8")


def _reg_record_bin_loader(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.abc import AdaptContext  # noqa: PLC0415
    from psycopg.adapt import AdaptersMap, RecursiveLoader  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    bin_fmt = pq.Format.BINARY
    unpack_i32 = _I32.unpack_from
    unpack_col = _REC_COL.unpack_from

    class _RecordBinLoader(RecursiveLoader):
        format = bin_fmt

        def __init__(self, oid: int, context: AdaptContext | None = None) -> None:
            super().__init__(oid, context)
            self._loaders: dict[int, Callable[[memoryview], object]] = {
                oids.OID_UNKNOWN: _decode_utf8_buf,
            }

        def load(self, data: Buffer) -> tuple[object, ...]:
            mv = memoryview(data)
            (ncols,) = unpack_i32(mv, 0)
            pos = 4
            vals: list[object] = []
            append = vals.append
            loaders = self._loaders
            for _ in range(ncols):
                col_oid, col_len = unpack_col(mv, pos)
                pos += 8
                if col_len < 0:
                    append(None)
                else:
                    cell = mv[pos : pos + col_len]
                    pos += col_len
                    fn = loaders.get(col_oid)
                    if fn is None:
                        fn = self._tx.get_loader(col_oid, bin_fmt).load
                        loaders[col_oid] = fn
                    append(fn(cell))
            mv.release()
            return tuple(vals)

    adapters.register_loader(oids.OID_RECORD, _RecordBinLoader)


def _reg_range_bin_loaders(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, RecursiveLoader  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    bin_fmt = pq.Format.BINARY
    for r_oid, subtype_oid in oids.RANGE_TO_SUBTYPE_OID.items():

        class _RangeBinLoader(RecursiveLoader):
            format = bin_fmt

            def load(self, data: Buffer, _sub_oid: int = subtype_oid) -> Range[object]:
                mv = memoryview(data)
                flags = mv[0]
                if flags & 0x01:
                    mv.release()
                    return Range(empty=True, lower_inc=False, upper_inc=False)
                pos = 1
                sub_loader = self._tx.get_loader(_sub_oid, bin_fmt)
                lower: object = None
                upper: object = None
                if not (flags & 0x08):
                    (llen,) = _I32.unpack_from(mv, pos)
                    pos += 4
                    lower = sub_loader.load(mv[pos : pos + llen])
                    pos += llen
                if not (flags & 0x10):
                    (ulen,) = _I32.unpack_from(mv, pos)
                    pos += 4
                    upper = sub_loader.load(mv[pos : pos + ulen])
                mv.release()
                return Range(
                    lower=lower,
                    upper=upper,
                    lower_inc=bool(flags & 0x02),
                    upper_inc=bool(flags & 0x04),
                )

        adapters.register_loader(r_oid, _RangeBinLoader)


def _decode_multirange_text(text: str, sub_oid: int) -> list[Range[object]]:
    return [decode_pg_range_text(part, sub_oid) for part in _MULTIRANGE_ELEM_RE.findall(text)]


def _reg_multirange_bin_loaders(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, RecursiveLoader  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    bin_fmt = pq.Format.BINARY
    for mr_oid, range_oid in oids.MULTIRANGE_TO_RANGE_OID.items():

        class _MultirangeBinLoader(RecursiveLoader):
            format = bin_fmt

            def load(self, data: Buffer, _r_oid: int = range_oid) -> list[object]:
                mv = memoryview(data)
                (count,) = _U32.unpack_from(mv, 0)
                pos = 4
                r_loader = self._tx.get_loader(_r_oid, bin_fmt)
                out: list[object] = []
                for _ in range(count):
                    (rlen,) = _I32.unpack_from(mv, pos)
                    pos += 4
                    out.append(r_loader.load(mv[pos : pos + rlen]))
                    pos += rlen
                mv.release()
                return out

        adapters.register_loader(mr_oid, _MultirangeBinLoader)


def _reg_fn_loaders(
    adapters: object,
    entries: tuple[tuple[int, bool, Callable[[Buffer], object]], ...],
) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Loader  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for oid, binary, fn in entries:

        class _FnLoader(Loader):
            format = pq.Format.BINARY if binary else pq.Format.TEXT

            def load(self, data: Buffer, _fn: Callable[[Buffer], object] = fn) -> object:
                return _fn(data)

        adapters.register_loader(oid, _FnLoader)


def _reg_psy_fallback_loaders(
    adapters: object,
    entries: tuple[tuple[int, Callable[[Buffer], object]], ...],
) -> None:
    from psycopg import DataError, pq  # noqa: PLC0415 — lazy driver import
    from psycopg.abc import Buffer as PsyBuffer  # noqa: PLC0415
    from psycopg.adapt import AdaptersMap, Loader, Transformer  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    bin_fmt = pq.Format.BINARY
    default_tx = Transformer()
    for oid, fallback in entries:
        psy_load = default_tx.get_loader(oid, bin_fmt).load

        class _PsyFallbackLoader(Loader):
            format = bin_fmt

            def load(
                self,
                data: PsyBuffer,
                _psy: Callable[[PsyBuffer], object] = psy_load,
                _fb: Callable[[Buffer], object] = fallback,
            ) -> object:
                try:
                    return _psy(data)
                except DataError:
                    return _fb(data)

        adapters.register_loader(oid, _PsyFallbackLoader)


def _decode_void(_data: object) -> None:
    return None



def register_pgdorm_loaders(adapters: object) -> None:
    """Register thin PG 18/19 Loader overrides on a psycopg AdaptersMap."""
    psy_fallback_entries: tuple[tuple[int, Callable[[Buffer], object]], ...] = (
        (oids.OID_DATE, decode_pg_date_bin),
        (oids.OID_TIME, decode_pg_time_bin),
        (oids.OID_TIMESTAMP, lambda d: decode_pg_timestamp_bin(d, utc=False)),
        (oids.OID_TIMESTAMPTZ, lambda d: decode_pg_timestamp_bin(d, utc=True)),
    )
    bin_entries: tuple[tuple[int, bool, Callable[[Buffer], object]], ...] = (
        (oids.OID_BYTEA, True, bytes),
        (oids.OID_INTERVAL, True, decode_pg_interval_bin),
        (oids.OID_POINT, True, _decode_point_bin),
        (oids.OID_BOX, True, _decode_box_bin),
        (oids.OID_TID, True, _decode_tid_bin),
        (oids.OID_PG_LSN, True, _decode_pg_lsn_bin),
        (oids.OID_XID, True, _decode_u32_bin),
        (oids.OID_XID8, True, _decode_xid8_bin),
        (oids.OID_MACADDR, True, _decode_macaddr_bin),
        (oids.OID_MACADDR8, True, _decode_macaddr_bin),
        (oids.OID_TSVECTOR, True, decode_pg_tsvector_bin),
        (oids.OID_VOID, True, _decode_void),
    )
    text_loaders: tuple[tuple[int, Callable[[str], object]], ...] = (
        (oids.OID_DATE, parse_pg_date_text),
        (oids.OID_TIME, parse_pg_time_text),
        (oids.OID_TIMESTAMP, parse_pg_timestamp_text),
        (oids.OID_TIMESTAMPTZ, parse_pg_timestamp_text),
        (oids.OID_INTERVAL, parse_pg_interval_text),
        (oids.OID_XID, int),
        (oids.OID_VOID, _decode_void),
        *((raw_oid, lambda s: s) for raw_oid in _RAW_TEXT_OIDS),
    )
    text_entries: tuple[tuple[int, bool, Callable[[Buffer], object]], ...] = (
        *((oid, False, lambda d, f=tfn: f(bytes(d).decode("utf-8"))) for oid, tfn in text_loaders),
        *(
            (
                r_oid,
                False,
                lambda d, so=sub_oid: decode_pg_range_text(bytes(d).decode("utf-8"), so),
            )
            for r_oid, sub_oid in oids.RANGE_TO_SUBTYPE_OID.items()
        ),
        *(
            (
                mr_oid,
                False,
                lambda d, so=oids.RANGE_TO_SUBTYPE_OID[r_oid]: _decode_multirange_text(
                    bytes(d).decode("utf-8"), so
                ),
            )
            for mr_oid, r_oid in oids.MULTIRANGE_TO_RANGE_OID.items()
        ),
    )
    _reg_psy_fallback_loaders(adapters, psy_fallback_entries)
    _reg_fn_loaders(adapters, (*bin_entries, *text_entries))
    _reg_record_bin_loader(adapters)
    _reg_range_bin_loaders(adapters)
    _reg_multirange_bin_loaders(adapters)


class _PgResExtractProto(Protocol):
    @property
    def ntuples(self) -> int: ...
    def get_value(self, row: int, column: int, /) -> bytes | None: ...


class _CurExtractProto(Protocol):
    @property
    def pgresult(self) -> _PgResExtractProto | None: ...


class _LoaderProto(Protocol):
    def load(self, data: bytes) -> object: ...


def _extract_raw_json_rows(cur: _CurExtractProto, cols: Sequence[ColumnDesc]) -> list[object]:
    pgres = cur.pgresult
    if pgres is None or pgres.ntuples == 0:
        return []
    get_val = pgres.get_value
    is_bin_jsonb = bool(cols and cols[0].type_oid == oids.OID_JSONB and cols[0].format_code == 1)
    return [
        None if (raw := get_val(r, 0)) is None else bytes(raw[1:] if is_bin_jsonb else raw)
        for r in range(pgres.ntuples)
    ]


def _decode_client_json_cell(raw: bytes | None, col: ColumnDesc, loader: _LoaderProto) -> object:
    if raw is None:
        return None
    if col.format_code == 1 and col.type_oid == oids.OID_DATE:
        return format_pg_date_days_iso(_I32.unpack_from(raw, 0)[0])
    if col.format_code == 1 and col.type_oid == oids.OID_TIME:
        return format_pg_time_us_iso(_I64.unpack_from(raw, 0)[0])
    val = loader.load(raw)
    if col.type_oid == oids.OID_TID:
        assert isinstance(val, tuple)
        return f"({val[0]},{val[1]})"
    if col.type_oid == oids.OID_TID_ARRAY:
        assert isinstance(val, list)
        return [f"({x[0]},{x[1]})" for x in val]
    return val


def _extract_client_json_rows(
    cur: _CurExtractProto, cols: tuple[ColumnDesc, ...], conn_adapters: object
) -> list[object]:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Transformer  # noqa: PLC0415

    pgres = cur.pgresult
    if pgres is None or pgres.ntuples == 0:
        return []
    get_val = pgres.get_value
    assert isinstance(conn_adapters, AdaptersMap)
    tx = Transformer(conn_adapters)
    bin_fmt, txt_fmt = pq.Format.BINARY, pq.Format.TEXT
    loaders = [tx.get_loader(c.type_oid, bin_fmt if c.format_code == 1 else txt_fmt) for c in cols]
    return [
        {
            col.name: _decode_client_json_cell(get_val(r, i), col, loaders[i])
            for i, col in enumerate(cols)
        }
        for r in range(pgres.ntuples)
    ]
