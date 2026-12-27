"""Client-side UTF-8 JSON row serialization with PG parity for BC dates, 24:00:00, and TIDs."""

import dataclasses
import json
import struct
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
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

from pgdorm.runtime._primitives._codecs_dec import (
    decode_text_value,
    format_pg_date_days_iso,
    format_pg_time_us_iso,
    get_binary_decoder,
)
from pgdorm.runtime._primitives._codecs_oids import (
    OID_DATE,
    OID_TID,
    OID_TID_ARRAY,
    OID_TIME,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_I32 = struct.Struct("!i")
_I64 = struct.Struct("!q")
_JSON_SPECIAL_OIDS = frozenset({OID_DATE, OID_TIME, OID_TID, OID_TID_ARRAY})

_STR_JSON_TYPES = (
    Decimal,
    UUID,
    IPv4Address,
    IPv6Address,
    IPv4Interface,
    IPv6Interface,
    IPv4Network,
    IPv6Network,
)


def _json_encode_default(obj: object) -> object:
    if isinstance(obj, _STR_JSON_TYPES):
        return str(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, timedelta):
        return obj.total_seconds()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, bytes):
        return "\\x" + obj.hex()
    return _json_encode_structured(obj)


def _table_to_json_dict(obj: object, cols: Mapping[object, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, col in cols.items():
        val = getattr(obj, getattr(col, "attr_name", str(name)))
        if getattr(col, "secret", False) and val is not None:
            val = "<redacted>"
        out[str(name)] = val
    return out


def _json_encode_structured(obj: object) -> object:
    cols = getattr(obj, "__pg_columns__", None)
    if isinstance(cols, Mapping):
        return _table_to_json_dict(obj, cols)
    dump_fn = getattr(obj, "model_dump", None)
    if callable(dump_fn):
        return dump_fn(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    raise TypeError(f"Cannot serialize {type(obj).__name__} to JSON")


def _row_to_json_obj(row: object, col_names: tuple[str, ...]) -> object:
    cols = getattr(row, "__pg_columns__", None)
    if isinstance(cols, Mapping):
        return _table_to_json_dict(row, cols)
    if dataclasses.is_dataclass(row) and not isinstance(row, type):
        return {f.name: getattr(row, f.name) for f in dataclasses.fields(row)}
    dump_fn = getattr(row, "model_dump", None)
    if callable(dump_fn):
        return dump_fn(mode="json")
    if isinstance(row, tuple) and len(row) == len(col_names):
        return dict(zip(col_names, row, strict=True))
    return row


def _format_tid_val(val: object) -> object:
    if isinstance(val, tuple) and len(val) == 2:
        return f"({val[0]},{val[1]})"
    return val


def _format_tid_arr(val: object) -> object:
    if isinstance(val, list):
        return [_format_tid_val(x) for x in val]
    return val


def _json_col_decoder(col: ColumnDesc) -> Callable[[memoryview, int, int], object]:
    oid = col.type_oid
    if col.format_code != 1:
        return lambda mv, off, ln: decode_text_value(mv, off, ln, oid)
    if oid == OID_DATE:
        return lambda mv, off, _ln: format_pg_date_days_iso(_I32.unpack_from(mv, off)[0])
    if oid == OID_TIME:
        return lambda mv, off, _ln: format_pg_time_us_iso(_I64.unpack_from(mv, off)[0])
    base = get_binary_decoder(oid)
    if oid == OID_TID:
        return lambda mv, off, ln: _format_tid_val(base(mv, off, ln))
    if oid == OID_TID_ARRAY:
        return lambda mv, off, ln: _format_tid_arr(base(mv, off, ln))
    return base


def _decode_raw_rows_for_json(
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
) -> list[dict[str, object]]:
    decoders = tuple(_json_col_decoder(c) for c in columns)
    names = tuple(c.name for c in columns)
    ncols = len(columns)
    unpack_i32 = _I32.unpack_from
    out: list[dict[str, object]] = []
    for raw in raw_rows:
        mv = memoryview(raw)
        pos = 2
        row_obj: dict[str, object] = {}
        for i in range(ncols):
            (flen,) = unpack_i32(mv, pos)
            pos += 4
            if flen < 0:
                row_obj[names[i]] = None
            else:
                row_obj[names[i]] = decoders[i](mv, pos, flen)
                pos += flen
        mv.release()
        out.append(row_obj)
    return out


def _encode_payload(payload: object) -> bytes:
    return json.dumps(
        payload,
        default=_json_encode_default,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def serialize_rows_to_json(
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object,
    single: bool,
    hydrate_fn: Callable[..., list[object]],
) -> bytes:
    """Serialize query rows into compact UTF-8 JSON bytes on the client."""
    use_raw = target is None and any(
        c.type_oid in _JSON_SPECIAL_OIDS and c.format_code == 1 for c in columns
    )
    if use_raw:
        items: list[object] = list(_decode_raw_rows_for_json(raw_rows, columns))
    else:
        col_names = tuple(c.name for c in columns)
        items = [
            _row_to_json_obj(r, col_names) for r in hydrate_fn(raw_rows, columns, target=target)
        ]
    if single:
        return b"null" if not items else _encode_payload(items[0])
    return _encode_payload(items)
