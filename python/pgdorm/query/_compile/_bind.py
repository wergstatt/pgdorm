"""Strict PostgreSQL parameter value validation, coercion, and PG-type inference."""

from collections.abc import Callable, Mapping, Sequence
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

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, PgType, Point, Range, dump_json
from pgdorm.query._clauses import coerce_uuid_str

_INT_TYPES = frozenset({"int2", "int4", "int8", "smallint", "integer", "bigint"})
_FLOAT_TYPES = frozenset({"float4", "float8", "real", "double precision"})
_TEMPORAL_INF_TYPES = frozenset(
    {"date", "timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"}
)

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
    IPv4Address: "inet",
    IPv6Address: "inet",
    IPv4Interface: "inet",
    IPv6Interface: "inet",
    IPv4Network: "cidr",
    IPv6Network: "cidr",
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


def _coerce_array(value: object, pg_info: PgType) -> list[object]:
    if isinstance(value, (str, bytes, bytearray, memoryview)) or not isinstance(value, Sequence):
        raise TypeError(
            f"expected sequence for array pg_type '{pg_info.canonical}', got {type(value).__name__}"
        )
    raw_elem = pg_info.elem_type or pg_info.canonical.removesuffix("[]")
    elem_info = PgType.parse(raw_elem) if isinstance(raw_elem, str) else raw_elem
    return [None if item is None else _coerce_for_pg_type(item, elem_info) for item in value]


def _coerce_uuid(value: object, _canon: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return coerce_uuid_str(value)
    raw_bytes = getattr(value, "bytes", None)
    if isinstance(raw_bytes, (bytes, bytearray)):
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
    if value is None:
        return None
    if isinstance(value, (dict, list, str, int, float, bool)):
        _ = dump_json(value)
        return value
    dump_fn = getattr(value, "model_dump", None)
    if callable(dump_fn):
        dumped = dump_fn(mode="json")
        _ = dump_json(dumped)
        return dumped
    return dump_json(value)


def _coerce_network(value: object, canon: str) -> object:
    if isinstance(
        value,
        (IPv4Address, IPv6Address, IPv4Interface, IPv6Interface, IPv4Network, IPv6Network, str),
    ):
        return value
    raise TypeError(
        f"expected network address or str for pg_type '{canon}', got {type(value).__name__}"
    )


type _CoercerFn = Callable[[object, str], object]

_COERCER_DISPATCH: dict[str, _CoercerFn] = {
    "uuid": _coerce_uuid,
    "bool": _coerce_bool,
    "boolean": _coerce_bool,
    "numeric": _coerce_numeric,
    "time": _coerce_time,
    "time without time zone": _coerce_time,
    "json": _coerce_json,
    "jsonb": _coerce_json,
    "inet": _coerce_network,
    "cidr": _coerce_network,
    **dict.fromkeys(_INT_TYPES, _coerce_int),
    **dict.fromkeys(_FLOAT_TYPES, _coerce_float),
}
