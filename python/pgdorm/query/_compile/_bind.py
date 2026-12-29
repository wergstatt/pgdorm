"""Strict PostgreSQL parameter value validation, coercion, and PG-type inference."""

import ipaddress
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Protocol, runtime_checkable
from uuid import UUID

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, EncodedJsonBytes, Interval, PgType, Point, Range, dump_json
from pgdorm.query._clauses import coerce_uuid_str, raise_value_error

_INT_TYPES = frozenset({"int2", "int4", "int8", "smallint", "integer", "bigint"})
_FLOAT_TYPES = frozenset({"float4", "float8", "real", "double precision"})
_TEMPORAL_INF_TYPES = frozenset(
    {
        "date",
        "interval",
        "timestamp",
        "timestamptz",
        "timestamp without time zone",
        "timestamp with time zone",
    }
)
_U32_TYPES = frozenset({"xid", "oid", "cid"})
_U64_TYPES = frozenset({"xid8", "oid8"})

_EXACT_TYPE_MAP: dict[type[object], str] = {
    bool: "bool",
    int: "int8",
    float: "float8",
    Decimal: "numeric",
    str: "text",
    bytes: "bytea",
    bytearray: "bytea",
    memoryview: "bytea",
    UUID: "uuid",
    date: "date",
    time: "time",
    timedelta: "interval",
    Interval: "interval",
    PgInfinity: "timestamptz",
    Point: "point",
    Box: "box",
    ipaddress.IPv4Address: "inet",
    ipaddress.IPv6Address: "inet",
    ipaddress.IPv4Interface: "inet",
    ipaddress.IPv6Interface: "inet",
    ipaddress.IPv4Network: "cidr",
    ipaddress.IPv6Network: "cidr",
}


def infer_pg_type_from_value(value: object) -> str:
    """Infer a canonical PostgreSQL type name from a Python literal value."""
    if value is None:
        return "text"
    if isinstance(value, Enum):
        return infer_pg_type_from_value(value.value)
    if isinstance(value, datetime):
        return "timestamptz" if value.tzinfo is not None else "timestamp"
    exact = _EXACT_TYPE_MAP.get(type(value))
    if exact is not None:
        return exact
    return _infer_composite_pg_type(value)


def _infer_list_pg_type(value: list[object] | tuple[object, ...]) -> str:
    for elem in value:
        if elem is not None:
            elem_t = infer_pg_type_from_value(elem)
            return elem_t if elem_t.endswith("[]") else f"{elem_t}[]"
    return "text[]"


def _infer_composite_pg_type(value: object) -> str:
    if isinstance(value, Range):
        return _infer_range_pg_type(value)
    if isinstance(value, Mapping):
        return "jsonb"
    if isinstance(value, (list, tuple)):
        return _infer_list_pg_type(value)
    for cls, pg_t in _EXACT_TYPE_MAP.items():
        if isinstance(value, cls):
            return pg_t
    return "text"


def _infer_range_pg_type(rng: Range[object]) -> str:
    sample = rng.lower if rng.lower is not None else rng.upper
    if isinstance(sample, datetime):
        return "tstzrange" if sample.tzinfo is not None else "tsrange"
    if isinstance(sample, date):
        return "daterange"
    if isinstance(sample, Decimal):
        return "numrange"
    return "int8range"


def coerce_bind_fast(value: object, pg_type_str: str | None) -> object:
    """Fast-path parameter coercion for `PreparedQuery.bind()` avoiding `PgType.parse`."""
    if value is None:
        return None
    if pg_type_str is not None and (
        type(value) is _EXACT_PASS_TYPES.get(pg_type_str)
        or (type(value) is Decimal and pg_type_str.startswith("numeric("))
    ):
        return value
    return coerce_bind_value(value, pg_type_str)[0]


def coerce_bind_value(
    value: object,
    pg_type_str: str | None,
    *,
    context: str | None = None,
) -> tuple[object, PgType, str | None]:
    """Validate and coerce a Python value for binding against `pg_type_str`."""
    raw_pg = pg_type_str or infer_pg_type_from_value(value)
    custom_tag = raw_pg if raw_pg.startswith("custom:") else None
    pg_info = PgType.parse(raw_pg)
    try:
        coerced = _coerce_for_pg_type(value, pg_info)
    except (TypeError, ValueError) as exc:
        if context:
            raise type(exc)(f"{context}: {exc}") from exc
        raise
    return coerced, pg_info, custom_tag


def _coerce_for_pg_type(value: object, pg_info: PgType) -> object:
    if value is None:
        return None
    if pg_info.is_array:
        return _coerce_array(value, pg_info)
    canon = pg_info.canonical
    if isinstance(value, PgInfinity):
        if canon not in _TEMPORAL_INF_TYPES:
            raise TypeError(f"PgInfinity is not valid for pg_type '{canon}'")
        return value
    if isinstance(value, Enum):
        value = value.value
    coercer = _COERCER_DISPATCH.get(canon)
    if coercer is not None:
        return coercer(value, canon)
    return value


_NONE_TYPE = type(None)
_TIMESTAMPTZ_TYPES = frozenset({"timestamptz", "timestamp with time zone"})
_EXACT_PASS_TYPES: dict[str, type[object]] = {
    **dict.fromkeys(_INT_TYPES, int),
    "bool": bool,
    "boolean": bool,
    "numeric": Decimal,
    **dict.fromkeys(("text", "varchar", "character varying", "bpchar", "character"), str),
    "uuid": UUID,
    "date": date,
    "bytea": bytes,
}


def _try_fast_pass_elem_list(
    values: Sequence[object], elem_info: PgType
) -> tuple[list[object] | None, type[object] | None]:
    canon = elem_info.canonical
    exact = None if elem_info.is_array else _EXACT_PASS_TYPES.get(canon)
    if exact is not None and set(map(type, values)) <= {exact, _NONE_TYPE}:
        return list(values), exact
    if (
        canon in _TIMESTAMPTZ_TYPES
        and set(map(type, values)) <= {datetime, _NONE_TYPE}
        and all(v is None or (isinstance(v, datetime) and v.tzinfo is not None) for v in values)
    ):
        return list(values), exact
    return None, exact


def _coerce_elem_list(
    values: Sequence[object],
    elem_info: PgType,
    *,
    ctx_prefix: str = "",
) -> list[object]:
    fast, exact = _try_fast_pass_elem_list(values, elem_info)
    if fast is not None:
        return fast
    out: list[object] = []
    for idx, item in enumerate(values):
        if item is None or type(item) is exact:
            out.append(item)
            continue
        try:
            out.append(_coerce_for_pg_type(item, elem_info))
        except (TypeError, ValueError) as exc:
            if ctx_prefix:
                raise type(exc)(f"{ctx_prefix} (row {idx}): {exc}") from exc
            raise
    return out


def coerce_unnest_column(
    values: Sequence[object],
    pg_type_str: str,
    *,
    ctx_prefix: str,
) -> tuple[list[object], PgType, str | None]:
    """Validate and coerce an `UNNEST` column array once with row-indexed error context."""
    elem_info = PgType.parse(pg_type_str)
    arr_raw = f"{pg_type_str}[]"
    arr_info = PgType.parse(arr_raw)
    custom_tag = arr_raw if pg_type_str.startswith("custom:") else None
    coerced = _coerce_elem_list(values, elem_info, ctx_prefix=ctx_prefix)
    return coerced, arr_info, custom_tag


def _coerce_array(value: object, pg_info: PgType) -> list[object]:
    if isinstance(value, (str, bytes, bytearray, memoryview)) or not isinstance(value, Sequence):
        raise TypeError(
            f"expected list or tuple for array pg_type '{pg_info.canonical}', "
            f"got {type(value).__name__}"
        )
    raw_elem = pg_info.elem_type or pg_info.canonical.removesuffix("[]")
    elem_info = PgType.parse(raw_elem) if isinstance(raw_elem, str) else raw_elem
    return _coerce_elem_list(value, elem_info)


@runtime_checkable
class _HasBytes(Protocol):
    @property
    def bytes(self) -> object: ...


@runtime_checkable
class _HasModelDump(Protocol):
    def model_dump(self, *, mode: str = "json") -> object: ...


def _coerce_uuid(value: object, _canon: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return coerce_uuid_str(value)
    if isinstance(value, _HasBytes) and isinstance(value.bytes, (bytes, bytearray)):
        raw_bytes = value.bytes
        if len(raw_bytes) != 16:
            raise TypeError(f"UUID.bytes must be 16 bytes, got {len(raw_bytes)}")
        return UUID(bytes=bytes(raw_bytes))
    raise TypeError(
        f"expected uuid.UUID or UUID str for pg_type 'uuid', got {type(value).__name__}"
    )


def _coerce_int(value: object, canon: str) -> int:
    if isinstance(value, bool):
        raise TypeError(f"boolean value {value!r} cannot be bound to integer pg_type '{canon}'")
    if not isinstance(value, int):
        raise TypeError(f"expected int for pg_type '{canon}', got {type(value).__name__}")
    return value


def _coerce_bool(value: object, canon: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"expected bool for pg_type '{canon}', got {type(value).__name__}")
    return value


def _coerce_float(value: object, canon: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise TypeError(f"expected float for pg_type '{canon}', got {type(value).__name__}")
    return float(value)


def _coerce_numeric(value: object, _canon: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise TypeError(
            f"expected Decimal/number for pg_type 'numeric', got {type(value).__name__}"
        )
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _coerce_time(value: object, _canon: str) -> time:
    if not isinstance(value, time) or value.tzinfo is not None:
        raise TypeError(
            f"expected naive datetime.time for pg_type 'time', got {type(value).__name__}"
        )
    return value


def _coerce_json(value: object, _canon: str) -> object:
    if isinstance(value, EncodedJsonBytes):
        return value
    if isinstance(value, tuple):
        return EncodedJsonBytes(dump_json(value).encode("utf-8"))
    if isinstance(value, (dict, list, str, int, float, bool)):
        _ = dump_json(value)
        return value
    if isinstance(value, _HasModelDump):
        dumped = value.model_dump(mode="json")
        _ = dump_json(dumped)
        return dumped
    return dump_json(value)


_NET_TYPES = (
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
    str,
)


def _coerce_network(value: object, canon: str) -> object:
    if isinstance(value, _NET_TYPES):
        return value
    raise TypeError(
        f"expected network address or str for pg_type '{canon}', got {type(value).__name__}"
    )


def _coerce_record(_value: object, _canon: str) -> object:
    raise TypeError("cannot bind PostgreSQL RECORD values directly")


def _coerce_uint(value: object, canon: str, *, max_val: int) -> int:
    if isinstance(value, bool):
        raise TypeError(f"boolean value {value!r} cannot be bound to pg_type '{canon}'")
    if not isinstance(value, int):
        raise TypeError(f"expected int for pg_type '{canon}', got {type(value).__name__}")
    if value < 0:
        raise OverflowError(f"value {value} is too small for pg_type '{canon}'")
    if value > max_val:
        raise OverflowError(f"value {value} is too large for pg_type '{canon}'")
    return value


def _coerce_u32(value: object, canon: str) -> int:
    return _coerce_uint(value, canon, max_val=(1 << 32) - 1)


def _coerce_u64(value: object, canon: str) -> int:
    return _coerce_uint(value, canon, max_val=(1 << 64) - 1)


def _coerce_timestamptz(value: object, _canon: str) -> object:
    if isinstance(value, datetime) and value.tzinfo is None:
        raise TypeError("expected timezone-aware datetime for pg_type 'timestamptz'")
    return value


def _coerce_pg_lsn(value: object, _canon: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected str for pg_type 'pg_lsn', got {type(value).__name__}")
    parts = value.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise_value_error(f"invalid pg_lsn literal: {value!r}")
    hi = lo = -1
    try:
        hi, lo = int(parts[0], 16), int(parts[1], 16)
    except ValueError:
        raise_value_error(f"invalid pg_lsn literal: {value!r}")
    if hi < 0 or lo < 0 or hi >= (1 << 32) or lo >= (1 << 32):
        raise_value_error(f"pg_lsn component out of range: {value!r}")
    return f"{hi:X}/{lo:X}"


def _coerce_tid(value: object, _canon: str) -> tuple[int, int]:
    if not isinstance(value, tuple):
        raise TypeError(
            f"expected 2-tuple (block, offset) for pg_type 'tid', got {type(value).__name__}"
        )
    if len(value) != 2:
        raise_value_error(f"tid tuple must have exactly 2 elements, got {len(value)}")
    blk, off = value
    if isinstance(blk, bool) or isinstance(off, bool):
        raise TypeError("boolean values are not valid for pg_type 'tid'")
    if not isinstance(blk, int) or not isinstance(off, int):
        raise TypeError("tid elements must be integers")
    if blk < 0 or blk >= (1 << 32) or off < 0 or off >= (1 << 16):
        raise OverflowError(f"tid {value!r} out of range")
    return (blk, off)


type _CoercerFn = Callable[[object, str], object]

_COERCER_DISPATCH: dict[str, _CoercerFn] = {
    "uuid": _coerce_uuid,
    "bool": _coerce_bool,
    "boolean": _coerce_bool,
    "numeric": _coerce_numeric,
    "time": _coerce_time,
    "time without time zone": _coerce_time,
    "timestamptz": _coerce_timestamptz,
    "timestamp with time zone": _coerce_timestamptz,
    "json": _coerce_json,
    "jsonb": _coerce_json,
    "inet": _coerce_network,
    "cidr": _coerce_network,
    "record": _coerce_record,
    "pg_lsn": _coerce_pg_lsn,
    "tid": _coerce_tid,
    **dict.fromkeys(_INT_TYPES, _coerce_int),
    **dict.fromkeys(_FLOAT_TYPES, _coerce_float),
    **dict.fromkeys(_U32_TYPES, _coerce_u32),
    **dict.fromkeys(_U64_TYPES, _coerce_u64),
}
