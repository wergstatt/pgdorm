"""Coerce PostgreSQL JSONB-serialized column values (from Select.include) into Python types."""

import dataclasses
from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal
from functools import lru_cache
from ipaddress import IPv4Interface, IPv6Interface, ip_address, ip_interface, ip_network
from typing import Protocol, get_args, get_origin, is_typeddict, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Point, Range, build_type_adapter
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name, oids_compatible


@runtime_checkable
class _HasTypeDecorator(Protocol):
    type_decorator: object


@runtime_checkable
class _HasProcessResult(Protocol):
    def process_result_value(self, value: object) -> object: ...


@runtime_checkable
class _HasPgType(Protocol):
    pg_type: object


@runtime_checkable
class _HasPyType(Protocol):
    py_type: object


@runtime_checkable
class _HasDescriptorGet(Protocol):
    def __get__(self, instance: object, owner: type[object] | None = None) -> object: ...


@runtime_checkable
class _HasDescriptorSet(Protocol):
    def __set__(self, instance: object, value: object) -> None: ...


def find_slot_getter(cls: type[object], name: str) -> Callable[[object], object] | None:
    """Return the bound `__get__` method of a class/slot descriptor on `cls.__mro__`, or None."""
    for base in cls.__mro__:
        desc = vars(base).get(name)
        if isinstance(desc, _HasDescriptorGet):
            return desc.__get__
    return None


def find_slot_setter(cls: type[object], name: str) -> Callable[[object, object], None] | None:
    """Return the bound `__set__` method of a class/slot descriptor on `cls.__mro__`, or None."""
    for base in cls.__mro__:
        desc = vars(base).get(name)
        if isinstance(desc, _HasDescriptorSet):
            return desc.__set__
    return None


def require_slot_setter(cls: type[object], name: str) -> Callable[[object, object], None]:
    """Return the bound `__set__` method of a required slot descriptor on `cls.__mro__`."""
    setter = find_slot_setter(cls, name)
    assert setter is not None, f"{cls.__name__} missing slot descriptor {name!r}"
    return setter


def check_column_oid_drift(
    owner_cls: type[object], col_name: str, col_obj: object, live_oid: int
) -> None:
    """Raise ValueError when a live wire OID drifts from the column's declared PG type."""
    if col_obj is None:
        return
    if isinstance(col_obj, _HasTypeDecorator) and col_obj.type_decorator is not None:
        return
    pg_type = col_obj.pg_type if isinstance(col_obj, _HasPgType) else None
    if not isinstance(pg_type, str) or not pg_type:
        return
    expected_oid = oid_for_pg_type_name(pg_type)
    if not oids_compatible(expected_oid, live_oid):
        raise ValueError(
            f'Schema drift hydrating column "{col_name}" on {owner_cls.__name__}: '
            f"expected {pg_type} (OID {expected_oid}), got OID {live_oid}"
        )


def _parse_inf(raw: str) -> PgInfinity | None:
    low = raw.strip().lower()
    if low in ("infinity", "+infinity", "inf", "+inf"):
        return PgInfinity.POSITIVE
    if low in ("-infinity", "-inf"):
        return PgInfinity.NEGATIVE
    return None


def _coerce_date(raw: str) -> date | PgInfinity:
    inf = _parse_inf(raw)
    return inf if inf is not None else date.fromisoformat(raw)


def _coerce_datetime(raw: str) -> datetime | PgInfinity:
    inf = _parse_inf(raw)
    if inf is not None:
        return inf
    return datetime.fromisoformat(raw.replace(" ", "T"))


def _coerce_bytea(val: object) -> object:
    if isinstance(val, str) and val.startswith("\\x"):
        return bytes.fromhex(val[2:])
    return val


def _prefers_interface(py_type: object) -> bool:
    if py_type in (IPv4Interface, IPv6Interface):
        return True
    if get_origin(py_type) is not None:
        args = [a for a in get_args(py_type) if a is not type(None)]
        return bool(args) and all(a in (IPv4Interface, IPv6Interface) for a in args)
    return False


def _coerce_inet(val: object, py_type: object) -> object:
    if not isinstance(val, str):
        return val
    if "/" in val or _prefers_interface(py_type):
        return ip_interface(val)
    return ip_address(val)


def _coerce_point(val: object) -> object:
    if isinstance(val, Point) or not isinstance(val, str):
        return val
    s = val.strip()
    if s.startswith("(") and s.endswith(")"):
        parts = s[1:-1].split(",")
        if len(parts) == 2:
            return Point(float(parts[0]), float(parts[1]))
    return val


def _coerce_box(val: object) -> object:
    if isinstance(val, Box) or not isinstance(val, str):
        return val
    cleaned = val.replace("(", "").replace(")", "")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) == 4:
        return Box(Point(float(parts[0]), float(parts[1])), Point(float(parts[2]), float(parts[3])))
    return val


def _strip_range_quotes(tok: str) -> str:
    s = tok.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('\\"', '"').replace('""', '"')
    return s


def _split_range_bounds(inner: str) -> tuple[str, str]:
    in_quotes = False
    for i, ch in enumerate(inner):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            return inner[:i], inner[i + 1 :]
    return inner, ""


def _parse_range_bound(tok: str, sub_fn: Callable[[str], object]) -> object:
    if not tok.strip():
        return None
    raw = _strip_range_quotes(tok)
    inf = _parse_inf(raw)
    return inf if inf is not None else sub_fn(raw)


_RANGE_SUB_PARSERS: dict[str, Callable[[str], object]] = {
    "int4range": int,
    "int8range": int,
    "numrange": Decimal,
    "daterange": _coerce_date,
    "tsrange": _coerce_datetime,
    "tstzrange": _coerce_datetime,
}


def _coerce_range(val: object, pg_type: str) -> object:
    if isinstance(val, Range) or not isinstance(val, str):
        return val
    if val == "empty":
        return Range(empty=True)
    if len(val) < 3 or val[0] not in "[(" or val[-1] not in "])":
        return val
    sub_fn = _RANGE_SUB_PARSERS.get(pg_type)
    if sub_fn is None:
        return val
    lo_s, hi_s = _split_range_bounds(val[1:-1])
    return Range(
        lower=_parse_range_bound(lo_s, sub_fn),
        upper=_parse_range_bound(hi_s, sub_fn),
        lower_inc=(val[0] == "["),
        upper_inc=(val[-1] == "]"),
    )


@lru_cache(maxsize=256)
def _jsonb_type_adapter(target: object) -> TypeAdapter[object]:
    return build_type_adapter(target)


def _coerce_typed_json(val: object, py_type: object) -> object:
    if not isinstance(val, (dict, list)):
        return val
    target = py_type
    if get_origin(py_type) is not None:
        non_none = [a for a in get_args(py_type) if a is not type(None)]
        if len(non_none) == 1:
            target = non_none[0]
    if isinstance(target, type) and (
        issubclass(target, BaseModel) or dataclasses.is_dataclass(target) or is_typeddict(target)
    ):
        return _jsonb_type_adapter(target).validate_python(val)
    return val


def _coerce_cidr(val: object) -> object:
    return ip_network(val, strict=False) if isinstance(val, str) else val


def _coerce_float(val: object) -> object:
    return float(val) if isinstance(val, int) and not isinstance(val, bool) else val


def _coerce_numeric(val: object) -> object:
    if isinstance(val, str):
        return Decimal(val)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return Decimal(str(val))
    return val


def _coerce_str_via(fn: Callable[[str], object]) -> Callable[[object], object]:
    return lambda v: fn(v) if isinstance(v, str) else v


_PG_TYPE_COERCERS: dict[str, Callable[[object], object]] = {
    "bytea": _coerce_bytea,
    "cidr": _coerce_cidr,
    "float4": _coerce_float,
    "float8": _coerce_float,
    "real": _coerce_float,
    "double precision": _coerce_float,
    "point": _coerce_point,
    "box": _coerce_box,
    "date": _coerce_str_via(_coerce_date),
    "time": _coerce_str_via(time.fromisoformat),
    "time without time zone": _coerce_str_via(time.fromisoformat),
    "timestamp": _coerce_str_via(_coerce_datetime),
    "timestamp without time zone": _coerce_str_via(_coerce_datetime),
    "timestamptz": _coerce_str_via(_coerce_datetime),
    "timestamp with time zone": _coerce_str_via(_coerce_datetime),
    "uuid": _coerce_str_via(UUID),
    "numeric": _coerce_numeric,
    "decimal": _coerce_numeric,
}


def coerce_jsonb_table_value(val: object, col_obj: object) -> object:
    """Coerce a JSONB-decoded field value into the expected Python type for `col_obj`."""
    if val is None or col_obj is None:
        return val
    raw_pg = col_obj.pg_type if isinstance(col_obj, _HasPgType) else ""
    pg_type = str(raw_pg or "").lower().split("(")[0].strip()
    py_type = col_obj.py_type if isinstance(col_obj, _HasPyType) else None
    if pg_type == "inet":
        return _coerce_inet(val, py_type)
    if pg_type in ("json", "jsonb"):
        td = col_obj.type_decorator if isinstance(col_obj, _HasTypeDecorator) else None
        if isinstance(td, _HasProcessResult):
            return td.process_result_value(val)
        return _coerce_typed_json(val, py_type)
    if pg_type in _RANGE_SUB_PARSERS:
        return _coerce_range(val, pg_type)
    fn = _PG_TYPE_COERCERS.get(pg_type)
    return fn(val) if fn is not None else val
