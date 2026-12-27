"""Compound PostgreSQL v3 binary encoders for ranges, multiranges, and N-D arrays."""

import struct
from collections.abc import Callable
from decimal import Decimal

from pgdorm.runtime._primitives import _codecs_oids as oids

_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_NUM_HDR = struct.Struct("!HhHH")
_NUM_PACK = tuple(struct.Struct(f"!HhHH{i}H").pack for i in range(16))
_NUM_PACK1 = _NUM_PACK[1]
_NUM_PACK2 = _NUM_PACK[2]
_POW10 = (1, 10, 100, 1000)
_ARR_HDR = struct.Struct("!iii")
_ARR_DIM = struct.Struct("!ii")
_NULL_LEN = b"\xff\xff\xff\xff"
_PACK_I32 = _I32.pack

type _ElemEncoder = Callable[[object, int], bytes | None]


def _pack_large_numeric(n: int, weight: int, sign: int, dscale: int) -> bytes:
    groups: list[int] = []
    while n:
        n, r = divmod(n, 10000)
        weight += 1
        if r or groups:
            groups.append(r)
    groups.reverse()
    ng = len(groups)
    if ng < 16:
        return _NUM_PACK[ng](ng, weight, sign, dscale, *groups)
    return _NUM_HDR.pack(ng, weight, sign, dscale) + struct.pack(f"!{ng}H", *groups)


def _pack_numeric_groups(n: int, exp: int, sign: int, dscale: int) -> bytes:
    if n == 0:
        return _NUM_HDR.pack(0, 0, 0x0000, dscale)
    if exp < 0:
        rem = (-exp) & 3
        if rem:
            n *= _POW10[4 - rem]
            exp -= 4 - rem
    elif exp > 0:
        rem = exp & 3
        if rem:
            n *= _POW10[rem]
            exp -= rem
    weight = (exp >> 2) - 1
    if n < 10000:
        return _NUM_PACK1(1, weight + 1, sign, dscale, n)
    if n < 100_000_000:
        q, r = divmod(n, 10000)
        if r == 0:
            return _NUM_PACK1(1, weight + 2, sign, dscale, q)
        return _NUM_PACK2(2, weight + 2, sign, dscale, q, r)
    return _pack_large_numeric(n, weight, sign, dscale)


def _encode_sci_decimal(dec: Decimal, sign: int) -> bytes:
    tup = dec.as_tuple()
    exp = tup.exponent
    assert isinstance(exp, int)
    n = 0
    for d in tup.digits:
        n = n * 10 + d
    return _pack_numeric_groups(n, exp, sign, -exp if exp < 0 else 0)


def _encode_special_numeric(s: str, sign: int) -> bytes:
    if s == "Infinity":
        return _NUM_HDR.pack(0, 0, 0xF000 if sign else 0xD000, 0)
    return _NUM_HDR.pack(0, 0, 0xC000, 0)


def encode_numeric(val: object) -> bytes:
    """Fast PostgreSQL binary NUMERIC encoder."""
    if isinstance(val, bool) or not isinstance(val, (Decimal, int)):
        raise TypeError(f"Expected Decimal for numeric, got {type(val).__name__}")
    if isinstance(val, int):
        return _pack_numeric_groups(-val if val < 0 else val, 0, 0x4000 if val < 0 else 0, 0)
    s = str(val)
    sign = 0x0000
    if s[0] == "-":
        sign = 0x4000
        s = s[1:]
    if not s[0].isdigit():
        return _encode_special_numeric(s, sign)
    if "E" in s:
        return _encode_sci_decimal(val, sign)
    dot = s.find(".")
    if dot < 0:
        return _pack_numeric_groups(int(s), 0, sign, 0)
    dscale = len(s) - dot - 1
    return _pack_numeric_groups(int(s[:dot] + s[dot + 1 :]), -dscale, sign, dscale)


def encode_range(val: object, subtype_oid: int, encode_elem: _ElemEncoder) -> bytes:
    if getattr(val, "empty", False):
        return b"\x01"
    lower = getattr(val, "lower", None)
    upper = getattr(val, "upper", None)
    flags = 0
    out = bytearray(1)
    if lower is None:
        flags |= 0x08
    else:
        if getattr(val, "lower_inc", True):
            flags |= 0x02
        lb = encode_elem(lower, subtype_oid)
        assert lb is not None
        out.extend(_I32.pack(len(lb)))
        out.extend(lb)
    if upper is None:
        flags |= 0x10
    else:
        if getattr(val, "upper_inc", False):
            flags |= 0x04
        ub = encode_elem(upper, subtype_oid)
        assert ub is not None
        out.extend(_I32.pack(len(ub)))
        out.extend(ub)
    out[0] = flags
    return bytes(out)


def encode_multirange(val: object, range_oid: int, encode_elem: _ElemEncoder) -> bytes:
    if not isinstance(val, (list, tuple)):
        raise TypeError(f"Expected list or tuple for multirange, got {type(val).__name__}")
    subtype_oid = oids.RANGE_TO_SUBTYPE_OID[range_oid]
    out = bytearray(_U32.pack(len(val)))
    for item in val:
        rb = encode_range(item, subtype_oid, encode_elem)
        out.extend(_I32.pack(len(rb)))
        out.extend(rb)
    return bytes(out)


def _measure_array_dims(
    seq: list[object] | tuple[object, ...], *, elem_oid: int = 0
) -> tuple[list[int], list[object]]:
    nest_types: tuple[type, ...] = (list,) if elem_oid == oids.OID_TID else (list, tuple)
    dims: list[int] = [len(seq)]
    cur: list[object] = list(seq)
    while cur and isinstance(cur[0], nest_types):
        sub_len = len(cur[0])
        nxt: list[object] = []
        for item in cur:
            if not isinstance(item, nest_types) or len(item) != sub_len:
                raise ValueError("Ragged multi-dimensional array cannot be binary-encoded")
            nxt.extend(item)
        dims.append(sub_len)
        cur = nxt
    return dims, cur


def encode_array_with_elem(
    val: object, elem_oid: int, encode_single: Callable[[object], bytes]
) -> bytes:
    if not isinstance(val, (list, tuple)):
        raise TypeError(f"expected list or tuple for array parameter, got {type(val).__name__}")
    if not val:
        return _ARR_HDR.pack(0, 0, elem_oid)
    dims, flat = _measure_array_dims(val, elem_oid=elem_oid)
    has_null = 1 if any(x is None for x in flat) else 0
    out = bytearray(_ARR_HDR.pack(len(dims), has_null, elem_oid))
    extend = out.extend
    for d in dims:
        extend(_ARR_DIM.pack(d, 1))
    pack_i32 = _PACK_I32
    null_len = _NULL_LEN
    for item in flat:
        if item is None:
            extend(null_len)
        else:
            eb = encode_single(item)
            extend(pack_i32(len(eb)))
            extend(eb)
    return bytes(out)


def encode_array(val: object, elem_oid: int, encode_elem: _ElemEncoder) -> bytes:
    def _single(item: object) -> bytes:
        eb = encode_elem(item, elem_oid)
        assert eb is not None
        return eb

    return encode_array_with_elem(val, elem_oid, _single)
