"""Compound PostgreSQL v3 binary encoders for ranges, multiranges, and N-D arrays."""

import struct
from collections.abc import Callable

from pgdorm.runtime._primitives import _codecs_oids as oids

_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_ARR_HDR = struct.Struct("!iii")
_ARR_DIM = struct.Struct("!ii")

type _ElemEncoder = Callable[[object, int], bytes | None]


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


def encode_array(val: object, elem_oid: int, encode_elem: _ElemEncoder) -> bytes:
    if not isinstance(val, (list, tuple)):
        raise TypeError(f"expected list or tuple for array parameter, got {type(val).__name__}")
    if not val:
        return _ARR_HDR.pack(0, 0, elem_oid)
    dims, flat = _measure_array_dims(val, elem_oid=elem_oid)
    has_null = 1 if any(x is None for x in flat) else 0
    out = bytearray(_ARR_HDR.pack(len(dims), has_null, elem_oid))
    for d in dims:
        out.extend(_ARR_DIM.pack(d, 1))
    for item in flat:
        if item is None:
            out.extend(_I32.pack(-1))
        else:
            eb = encode_elem(item, elem_oid)
            assert eb is not None
            out.extend(_I32.pack(len(eb)))
            out.extend(eb)
    return bytes(out)
