"""PostgreSQL text-format value and text-array decoders."""

import json
from collections.abc import Callable
from decimal import Decimal

from pgdorm.runtime._primitives import _codecs_oids as oids

_INT_TEXT_OIDS = frozenset(
    {
        oids.OID_INT2,
        oids.OID_INT4,
        oids.OID_INT8,
        oids.OID_OID,
        oids.OID_XID,
        oids.OID_XID8,
        oids.OID_OID8,
    }
)


def _read_quoted_array_elem(inner: str, start: int) -> tuple[str, int]:
    i = start + 1
    n = len(inner)
    chars: list[str] = []
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            chars.append(inner[i + 1])
            i += 2
        elif ch == '"':
            i += 1
            break
        else:
            chars.append(ch)
            i += 1
    if i < n and inner[i] == ",":
        i += 1
    return "".join(chars), i


def _read_unquoted_array_elem(inner: str, start: int) -> tuple[str | None, int]:
    comma = inner.find(",", start)
    if comma < 0:
        tok = inner[start:]
        next_i = len(inner)
    else:
        tok = inner[start:comma]
        next_i = comma + 1
    return (None if tok == "NULL" else tok), next_i


def _parse_pg_text_array(raw: str, elem_oid: int) -> list[object]:
    if not raw.startswith("{") or not raw.endswith("}"):
        return []
    inner = raw[1:-1]
    if not inner:
        return []
    out: list[object] = []
    i = 0
    n = len(inner)
    while i < n:
        if inner[i] == '"':
            tok, i = _read_quoted_array_elem(inner, i)
            out.append(_decode_text_str(tok, elem_oid))
        else:
            maybe_tok, i = _read_unquoted_array_elem(inner, i)
            out.append(None if maybe_tok is None else _decode_text_str(maybe_tok, elem_oid))
    return out


_TEXT_SCALAR_CONVERTERS: dict[int, Callable[[str], object]] = {
    oids.OID_BOOL: lambda r: r in ("t", "true", "1"),
    oids.OID_FLOAT4: float,
    oids.OID_FLOAT8: float,
    oids.OID_NUMERIC: Decimal,
    oids.OID_JSON: json.loads,
    oids.OID_JSONB: json.loads,
    **dict.fromkeys(_INT_TEXT_OIDS, int),
}


_RAW_TEXT_ARRAY_OIDS = frozenset({oids.OID_POINT_ARRAY, oids.OID_BOX_ARRAY})


def _decode_text_str(raw: str, oid: int) -> object:
    conv = _TEXT_SCALAR_CONVERTERS.get(oid)
    if conv is not None:
        return conv(raw)
    elem_oid = oids.ARRAY_TO_ELEM_OID.get(oid)
    if elem_oid is not None and oid not in _RAW_TEXT_ARRAY_OIDS:
        return _parse_pg_text_array(raw, elem_oid)
    return raw


def decode_text_value(buf: bytes | memoryview, off: int, length: int, oid: int) -> object:
    raw = bytes(buf[off : off + length]).decode("utf-8")
    return _decode_text_str(raw, oid)
