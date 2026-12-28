"""Custom psycopg 3.3+ Dumper overrides for PG 18/19 lossless types."""

import operator
import struct
from collections.abc import Buffer, Callable, Sequence
from typing import Protocol

from pgdorm.model import Box, Interval, Point
from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._pg_codecs import (
    _ARRAY_WRAPPERS,
    _MULTIRANGE_WRAPPERS,
    _NULL_WRAPPERS,
    _RANGE_WRAPPERS,
    _TEXT_OIDS,
    _TEXT_WRAPPERS,
    _InfBase,
    _InfDate,
    _InfInterval,
    _InfTimestamp,
    _InfTimestamptz,
    _PgLsn,
    _PgOid8,
    _PgTid,
    _PgXid,
    _PgXid8,
    _RawJsonbBytes,
    _RawJsonBytes,
    _TypedArray,
    _TypedMultirange,
    _TypedNull,
    _TypedRange,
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
_POINT = struct.Struct("!dd")
_BOX = struct.Struct("!dddd")
_HDR_0D = struct.Struct("!iiI").pack
_HDR_1D = struct.Struct("!iiIii").pack
_NULL_HDR = _I32.pack(-1)
_SEP1 = _I32.pack(1)
_SEP2 = _I32.pack(2)
_SEP4 = _I32.pack(4)
_SEP8 = _I32.pack(8)
_SEP16 = _I32.pack(16)
_SEP32 = _I32.pack(32)
_NONE_TYPE = type(None)
_UUID_BYTES = operator.attrgetter("bytes")
_BOOL_BIN_MAP: dict[object, bytes] = {
    False: b"\x00\x00\x00\x01\x00",
    True: b"\x00\x00\x00\x01\x01",
    None: _NULL_HDR,
}
_DIRECT_FIXED_BIN: dict[int, tuple[bytes, Callable[[object], bytes]]] = {
    oids.OID_INT2: (_SEP2, _I16.pack),
    oids.OID_INT4: (_SEP4, _I32.pack),
    oids.OID_INT8: (_SEP8, _I64.pack),
    oids.OID_FLOAT4: (_SEP4, _F32.pack),
    oids.OID_FLOAT8: (_SEP8, _F64.pack),
    oids.OID_UUID: (_SEP16, _UUID_BYTES),
}
_TX_FIXED_BIN_SEP: dict[int, bytes] = {
    oids.OID_TIMESTAMPTZ: _SEP8,
    oids.OID_TIMESTAMP: _SEP8,
    oids.OID_DATE: _SEP4,
    oids.OID_TIME: _SEP8,
    oids.OID_INTERVAL: _SEP16,
    oids.OID_PG_LSN: _SEP8,
    oids.OID_OID: _SEP4,
    oids.OID_XID: _SEP4,
    oids.OID_XID8: _SEP8,
    oids.OID_OID8: _SEP8,
    oids.OID_POINT: _SEP16,
    oids.OID_BOX: _SEP32,
}

_PG_DATE_POS_INF = 0x7FFFFFFF
_PG_DATE_NEG_INF = -0x80000000
_PG_TS_POS_INF = 0x7FFFFFFFFFFFFFFF
_PG_TS_NEG_INF = -0x8000000000000000
_PG_IV_POS_INF = _INTERVAL.pack(_PG_TS_POS_INF, _PG_DATE_POS_INF, _PG_DATE_POS_INF)
_PG_IV_NEG_INF = _INTERVAL.pack(_PG_TS_NEG_INF, _PG_DATE_NEG_INF, _PG_DATE_NEG_INF)


def _encode_interval_text(iv: Interval) -> bytes:
    parts: list[str] = []
    if iv.months:
        parts.append(f"{iv.months} mon")
    if iv.days:
        parts.append(f"{iv.days} day")
    if iv.microseconds or not parts:
        parts.append(f"{iv.microseconds} us")
    return " ".join(parts).encode("ascii")


def _quote_range_text_elem(raw: bytes) -> bytes:
    s = raw.decode("utf-8")
    if any(ch in s for ch in (",", '"', "\\", "(", ")", "[", "]", " ")):
        esc = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{esc}"'.encode()
    return raw


def _inf_txt(obj: _InfBase) -> bytes:
    return b"infinity" if obj.positive else b"-infinity"


type _DumpElemFn = Callable[[object], Buffer | None]


def _dump_range_text(dump_elem: _DumpElemFn, obj: _TypedRange) -> bytes:
    if obj.empty:
        return b"empty"
    out = bytearray(b"[" if obj.lower_inc else b"(")
    if obj.lower is not None:
        lb = dump_elem(obj.lower)
        assert lb is not None
        out.extend(_quote_range_text_elem(bytes(lb)))
    out.append(ord(","))
    if obj.upper is not None:
        ub = dump_elem(obj.upper)
        assert ub is not None
        out.extend(_quote_range_text_elem(bytes(ub)))
    out.append(ord("]") if obj.upper_inc else ord(")"))
    return bytes(out)


def _dump_range_bin(dump_elem: _DumpElemFn, obj: _TypedRange) -> bytes:
    if obj.empty:
        return b"\x01"
    flags = 0
    out = bytearray(1)
    if obj.lower is None:
        flags |= 0x08
    else:
        if obj.lower_inc:
            flags |= 0x02
        lb = dump_elem(obj.lower)
        assert lb is not None
        lb_b = bytes(lb)
        out.extend(_I32.pack(len(lb_b)))
        out.extend(lb_b)
    if obj.upper is None:
        flags |= 0x10
    else:
        if obj.upper_inc:
            flags |= 0x04
        ub = dump_elem(obj.upper)
        assert ub is not None
        ub_b = bytes(ub)
        out.extend(_I32.pack(len(ub_b)))
        out.extend(ub_b)
    out[0] = flags
    return bytes(out)


def _reg_range_dumpers(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, PyFormat, RecursiveDumper  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for r_oid, r_cls in _RANGE_WRAPPERS.items():

        class _RangeTxt(RecursiveDumper):
            format = pq.Format.TEXT
            oid = r_oid

            def dump(self, obj: _TypedRange) -> bytes:
                return _dump_range_text(
                    lambda x: self._tx.get_dumper(x, PyFormat.TEXT).dump(x), obj
                )

        class _RangeBin(RecursiveDumper):
            format = pq.Format.BINARY
            oid = r_oid

            def dump(self, obj: _TypedRange) -> bytes:
                return _dump_range_bin(
                    lambda x: self._tx.get_dumper(x, PyFormat.BINARY).dump(x), obj
                )

        adapters.register_dumper(r_cls, _RangeTxt)
        adapters.register_dumper(r_cls, _RangeBin)


def _reg_multirange_dumpers(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, PyFormat, RecursiveDumper  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for mr_oid, mr_cls in _MULTIRANGE_WRAPPERS.items():

        class _MrTxt(RecursiveDumper):
            format = pq.Format.TEXT
            oid = mr_oid

            def dump(self, obj: _TypedMultirange) -> bytes:
                parts: list[bytes] = []
                for item in obj.items:
                    rb = self._tx.get_dumper(item, PyFormat.TEXT).dump(item)
                    assert rb is not None
                    parts.append(bytes(rb))
                return b"{" + b",".join(parts) + b"}"

        class _MrBin(RecursiveDumper):
            format = pq.Format.BINARY
            oid = mr_oid

            def dump(self, obj: _TypedMultirange) -> bytes:
                out = bytearray(_U32.pack(len(obj.items)))
                for item in obj.items:
                    rb = self._tx.get_dumper(item, PyFormat.BINARY).dump(item)
                    assert rb is not None
                    rb_b = bytes(rb)
                    out.extend(_I32.pack(len(rb_b)))
                    out.extend(rb_b)
                return bytes(out)

        adapters.register_dumper(mr_cls, _MrTxt)
        adapters.register_dumper(mr_cls, _MrBin)


type _ScalarDumperSpec = tuple[
    type[object], int, Callable[[object], bytes], Callable[[object], bytes]
]


def _reg_scalar_pairs(
    adapters: object,
    specs: tuple[_ScalarDumperSpec, ...],
) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Dumper  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for cls, pg_oid, txt_fn, bin_fn in specs:

        class _TxtDumper(Dumper):
            format = pq.Format.TEXT
            oid = pg_oid

            def dump(self, obj: object, _fn: Callable[[object], bytes] = txt_fn) -> bytes:
                return _fn(obj)

        class _BinDumper(Dumper):
            format = pq.Format.BINARY
            oid = pg_oid

            def dump(self, obj: object, _fn: Callable[[object], bytes] = bin_fn) -> bytes:
                return _fn(obj)

        adapters.register_dumper(cls, _TxtDumper)
        adapters.register_dumper(cls, _BinDumper)


def _flatten_array(
    node: Sequence[object], dims: list[int], depth: int, leaves: list[object]
) -> None:
    if len(node) != dims[depth]:
        raise ValueError("Ragged multidimensional arrays are not supported by PostgreSQL")
    if depth + 1 == len(dims):
        leaves.extend(node)
        return
    for child in node:
        if not isinstance(child, list):
            raise TypeError("Ragged multidimensional arrays are not supported")
        _flatten_array(child, dims, depth + 1, leaves)


def _ensure_all_empty_lists(node: Sequence[object], depth: int) -> None:
    for child in node:
        if not isinstance(child, list):
            raise TypeError("Ragged multidimensional arrays are not supported")
        if depth == 0:
            if child:
                raise ValueError("Ragged multidimensional arrays are not supported by PostgreSQL")
        else:
            _ensure_all_empty_lists(child, depth - 1)


def _array_dims_and_leaves(items: Sequence[object]) -> tuple[list[int], Sequence[object]]:
    if not items:
        return [], []
    dims: list[int] = [len(items)]
    cur: object = items[0]
    if not isinstance(cur, list) and list not in set(map(type, items)):
        return dims, items
    while isinstance(cur, list):
        if not cur:
            _ensure_all_empty_lists(items, len(dims) - 1)
            return [], []
        dims.append(len(cur))
        cur = cur[0]
    leaves: list[object] = []
    _flatten_array(items, dims, 0, leaves)
    return dims, leaves


def _quote_pg_array_text_elem(raw: bytes) -> bytes:
    s = raw.decode("utf-8")
    if not s or s.upper() == "NULL" or any(ch in s for ch in (",", '"', "\\", "{", "}", " ")):
        esc = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{esc}"'.encode()
    return raw


def _dump_array_text(dump_elem: _DumpElemFn, node: Sequence[object], sep: bytes) -> bytes:
    parts: list[bytes] = []
    for item in node:
        if item is None:
            parts.append(b"NULL")
        elif isinstance(item, list):
            parts.append(_dump_array_text(dump_elem, item, sep))
        else:
            b = dump_elem(item)
            assert b is not None
            parts.append(_quote_pg_array_text_elem(bytes(b)))
    return b"{" + sep.join(parts) + b"}"


def _pack_array_hdr(dims: list[int], has_null: int, elem_oid: int) -> bytes:
    if len(dims) == 1:
        return _HDR_1D(1, has_null, elem_oid, dims[0], 1)
    parts: list[bytes] = [_HDR_0D(len(dims), has_null, elem_oid)]
    for d in dims:
        parts.append(_I32.pack(d))
        parts.append(_SEP1)
    return b"".join(parts)


def _dump_text_leaves_bin(
    dims: list[int],
    leaves: Sequence[object],
    elem_oid: int,
    types: set[type[object]],
) -> bytes | None:
    if not (types <= {str, _NONE_TYPE}):
        return None
    pack_i32 = _I32.pack
    has_null = 1 if _NONE_TYPE in types else 0
    parts: list[bytes] = [_pack_array_hdr(dims, has_null, elem_oid)]
    append = parts.append
    for leaf in leaves:
        if isinstance(leaf, str):
            raw = leaf.encode("utf-8")
            append(pack_i32(len(raw)))
            append(raw)
        else:
            append(_NULL_HDR)
    return b"".join(parts)


def _dump_fixed_direct_bin(
    dims: list[int],
    leaves: Sequence[object],
    elem_oid: int,
    types: set[type[object]],
) -> bytes | None:
    if elem_oid == oids.OID_BOOL:
        has_null = 1 if _NONE_TYPE in types else 0
        return _pack_array_hdr(dims, has_null, elem_oid) + b"".join(
            map(_BOOL_BIN_MAP.__getitem__, leaves)
        )
    spec = _DIRECT_FIXED_BIN.get(elem_oid)
    if spec is None:
        return None
    sep, pack_fn = spec
    if _NONE_TYPE not in types:
        return _pack_array_hdr(dims, 0, elem_oid) + sep + sep.join(map(pack_fn, leaves))
    hdr = _pack_array_hdr(dims, 1, elem_oid)
    return hdr + b"".join(_NULL_HDR if x is None else sep + pack_fn(x) for x in leaves)


def _dump_tx_fixed_bin[F](
    tx: _HasGetDumper[F],
    py_fmt: F,
    dims: list[int],
    leaves: Sequence[object],
    elem_oid: int,
    types: set[type[object]],
) -> bytes | None:
    sep = _TX_FIXED_BIN_SEP.get(elem_oid)
    if sep is None or len(types) != 1 or _NONE_TYPE in types:
        return None
    elem_fn = tx.get_dumper(leaves[0], py_fmt).dump
    chunks = [b for x in leaves if (b := elem_fn(x)) is not None]
    return _pack_array_hdr(dims, 0, elem_oid) + sep + sep.join(chunks)


def _dump_1d_str_array_bin(items: Sequence[object], elem_oid: int) -> bytes | None:
    if not items:
        return _HDR_0D(0, 0, elem_oid)
    parts: list[bytes] = [_HDR_1D(1, 0, elem_oid, len(items), 1)]
    pack_i32 = _I32.pack
    append = parts.append
    for item in items:
        if type(item) is not str:
            return None
        raw = item.encode("utf-8")
        append(pack_i32(len(raw)))
        append(raw)
    return b"".join(parts)


def _dump_array_bin[F](
    tx: _HasGetDumper[F],
    py_fmt: F,
    items: Sequence[object],
    elem_oid: int,
) -> bytes:
    if elem_oid in _TEXT_OIDS and (fast_str := _dump_1d_str_array_bin(items, elem_oid)) is not None:
        return fast_str
    dims, leaves = _array_dims_and_leaves(items)
    if not dims:
        return _HDR_0D(0, 0, elem_oid)
    types = set(map(type, leaves))
    if elem_oid in _TEXT_OIDS and (fast := _dump_text_leaves_bin(dims, leaves, elem_oid, types)):
        return fast
    if (fast := _dump_fixed_direct_bin(dims, leaves, elem_oid, types)) is not None:
        return fast
    if (fast := _dump_tx_fixed_bin(tx, py_fmt, dims, leaves, elem_oid, types)) is not None:
        return fast
    dump_elem = _make_cached_elem_dumper(tx, py_fmt)
    pack_i32 = _I32.pack
    has_null = 1 if _NONE_TYPE in types else 0
    buf = bytearray(_pack_array_hdr(dims, has_null, elem_oid))
    for leaf in leaves:
        if leaf is None:
            buf.extend(_NULL_HDR)
        else:
            b = dump_elem(leaf)
            assert b is not None
            raw = b if isinstance(b, (bytes, bytearray, memoryview)) else memoryview(b)
            buf.extend(pack_i32(len(raw)))
            buf.extend(raw)
    return bytes(buf)


class _HasDump(Protocol):
    def dump(self, obj: object, /) -> Buffer | None: ...


class _HasGetDumper[F](Protocol):
    def get_dumper(self, obj: object, py_fmt: F, /) -> _HasDump: ...


def _make_cached_elem_dumper[F](tx: _HasGetDumper[F], py_fmt: F) -> _DumpElemFn:
    cache: dict[type[object], _DumpElemFn] = {}

    def _dump(x: object) -> Buffer | None:
        t = type(x)
        fn = cache.get(t)
        if fn is None:
            fn = tx.get_dumper(x, py_fmt).dump
            cache[t] = fn
        return fn(x)

    return _dump


def _reg_array_dumpers(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, PyFormat, RecursiveDumper  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for arr_oid, arr_cls in _ARRAY_WRAPPERS.items():
        elem_oid = oids.ARRAY_TO_ELEM_OID[arr_oid]
        sep = b";" if arr_oid == oids.OID_BOX_ARRAY else b","

        class _ArrTxt(RecursiveDumper):
            format = pq.Format.TEXT
            oid = arr_oid

            def dump(self, obj: _TypedArray, _sep: bytes = sep) -> bytes:
                return _dump_array_text(
                    _make_cached_elem_dumper(self._tx, PyFormat.TEXT), obj.items, _sep
                )

        class _ArrBin(RecursiveDumper):
            format = pq.Format.BINARY
            oid = arr_oid

            def dump(self, obj: _TypedArray, _elem_oid: int = elem_oid) -> bytes:
                return _dump_array_bin(self._tx, PyFormat.BINARY, obj.items, _elem_oid)

        adapters.register_dumper(arr_cls, _ArrTxt)
        adapters.register_dumper(arr_cls, _ArrBin)


def _reg_null_dumpers(adapters: object) -> None:
    from psycopg import pq  # noqa: PLC0415 — lazy driver import
    from psycopg.adapt import AdaptersMap, Dumper  # noqa: PLC0415

    assert isinstance(adapters, AdaptersMap)
    for pg_oid, cls in _NULL_WRAPPERS.items():

        class _NullTxt(Dumper):
            format = pq.Format.TEXT
            oid = pg_oid

            def dump(self, obj: _TypedNull) -> None:
                return None

        class _NullBin(Dumper):
            format = pq.Format.BINARY
            oid = pg_oid

            def dump(self, obj: _TypedNull) -> None:
                return None

        adapters.register_dumper(cls, _NullTxt)
        adapters.register_dumper(cls, _NullBin)


def _typed_spec[T](
    cls: type[T],
    pg_oid: int,
    txt_fn: Callable[[T], bytes],
    bin_fn: Callable[[T], bytes],
) -> tuple[type[object], int, Callable[[object], bytes], Callable[[object], bytes]]:
    def _txt(obj: object) -> bytes:
        assert isinstance(obj, cls)
        return txt_fn(obj)

    def _bin(obj: object) -> bytes:
        assert isinstance(obj, cls)
        return bin_fn(obj)

    return (cls, pg_oid, _txt, _bin)


def register_pgdorm_dumpers(adapters: object) -> None:
    """Register thin PG 18/19 Dumper overrides on a psycopg AdaptersMap."""
    specs = (
        _typed_spec(
            _InfDate,
            oids.OID_DATE,
            _inf_txt,
            lambda o: _I32.pack(_PG_DATE_POS_INF if o.positive else _PG_DATE_NEG_INF),
        ),
        _typed_spec(
            _InfTimestamp,
            oids.OID_TIMESTAMP,
            _inf_txt,
            lambda o: _I64.pack(_PG_TS_POS_INF if o.positive else _PG_TS_NEG_INF),
        ),
        _typed_spec(
            _InfTimestamptz,
            oids.OID_TIMESTAMPTZ,
            _inf_txt,
            lambda o: _I64.pack(_PG_TS_POS_INF if o.positive else _PG_TS_NEG_INF),
        ),
        _typed_spec(
            _InfInterval,
            oids.OID_INTERVAL,
            _inf_txt,
            lambda o: _PG_IV_POS_INF if o.positive else _PG_IV_NEG_INF,
        ),
        _typed_spec(
            Interval,
            oids.OID_INTERVAL,
            _encode_interval_text,
            lambda o: _INTERVAL.pack(o.microseconds, o.days, o.months),
        ),
        _typed_spec(
            Point,
            oids.OID_POINT,
            lambda o: f"({o.x},{o.y})".encode("ascii"),
            lambda o: _POINT.pack(float(o.x), float(o.y)),
        ),
        _typed_spec(
            Box,
            oids.OID_BOX,
            lambda o: f"(({o.high.x},{o.high.y}),({o.low.x},{o.low.y}))".encode("ascii"),
            lambda o: _BOX.pack(float(o.high.x), float(o.high.y), float(o.low.x), float(o.low.y)),
        ),
        _typed_spec(
            _PgTid,
            oids.OID_TID,
            lambda o: f"({o.block},{o.offset})".encode("ascii"),
            lambda o: _TID.pack(o.block, o.offset),
        ),
        _typed_spec(
            _PgLsn,
            oids.OID_PG_LSN,
            lambda o: f"{(o.value >> 32):X}/{(o.value & 0xFFFFFFFF):X}".encode("ascii"),
            lambda o: _U64.pack(o.value),
        ),
        _typed_spec(
            _PgXid,
            oids.OID_XID,
            lambda o: str(o.value).encode("ascii"),
            lambda o: _U32.pack(o.value),
        ),
        _typed_spec(
            _PgXid8,
            oids.OID_XID8,
            lambda o: str(o.value).encode("ascii"),
            lambda o: _U64.pack(o.value),
        ),
        _typed_spec(
            _PgOid8,
            oids.OID_OID8,
            lambda o: str(o.value).encode("ascii"),
            lambda o: _U64.pack(o.value),
        ),
        _typed_spec(_RawJsonBytes, oids.OID_JSON, lambda o: o.data, lambda o: o.data),
        _typed_spec(_RawJsonbBytes, oids.OID_JSONB, lambda o: o.data, lambda o: b"\x01" + o.data),
        *(
            _typed_spec(
                t_cls,
                t_oid,
                lambda o: o.value.encode("utf-8"),
                lambda o: o.value.encode("utf-8"),
            )
            for t_oid, t_cls in _TEXT_WRAPPERS.items()
        ),
    )
    _reg_scalar_pairs(adapters, specs)
    _reg_null_dumpers(adapters)
    _reg_array_dumpers(adapters)
    _reg_range_dumpers(adapters)
    _reg_multirange_dumpers(adapters)
