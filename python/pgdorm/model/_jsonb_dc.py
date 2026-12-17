"""Zero-dependency stdlib `@dataclass` JSONB adapter fallback (used when `pydantic` is absent)."""

import json
import math
from collections.abc import Callable
from dataclasses import MISSING, fields, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import Enum
from types import NoneType, UnionType
from typing import Annotated, TypeAliasType, Union, get_args, get_origin, get_type_hints
from uuid import UUID

type _JsonScalar = bool | int | float | str | None
type _JsonVal = _JsonScalar | list[_JsonVal] | dict[str, _JsonVal]


def _unwrap_hint(tp: object) -> object:
    while True:
        if isinstance(tp, TypeAliasType):
            tp = tp.__value__
        elif get_origin(tp) is Annotated:
            tp = get_args(tp)[0]
        else:
            return tp


def _unwrap_optional(tp: object) -> tuple[object, bool]:
    tp = _unwrap_hint(tp)
    if get_origin(tp) in (Union, UnionType):
        arms = [_unwrap_hint(a) for a in get_args(tp)]
        non_none = [a for a in arms if a is not NoneType]
        if NoneType in arms and len(non_none) == 1:
            return non_none[0], True
    return tp, False


def _encode_bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"Expected bool, got {type(value).__name__}")
    return value


def _encode_int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"Expected int, got {type(value).__name__}")
    return value


def _encode_float(value: object) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"Expected float, got {type(value).__name__}")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError(f"Expected finite float, got {value!r}")
    return fval


def _encode_str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"Expected str, got {type(value).__name__}")
    return value


def _encode_uuid(value: object) -> str:
    if not isinstance(value, UUID):
        raise TypeError(f"Expected UUID, got {type(value).__name__}")
    return str(value)


def _encode_datetime(value: object) -> str:
    if not isinstance(value, datetime):
        raise TypeError(f"Expected datetime, got {type(value).__name__}")
    return value.isoformat()


def _encode_date(value: object) -> str:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"Expected date, got {type(value).__name__}")
    return value.isoformat()


def _encode_time(value: object) -> str:
    if not isinstance(value, time):
        raise TypeError(f"Expected time, got {type(value).__name__}")
    return value.isoformat()


def _encode_decimal(value: object) -> str:
    if not isinstance(value, Decimal):
        raise TypeError(f"Expected Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"Expected finite Decimal, got {value!r}")
    return str(value)


def _decode_uuid(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    raise TypeError(f"Expected UUID or str, got {type(value).__name__}")


def _decode_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    raise TypeError(f"Expected datetime or ISO str, got {type(value).__name__}")


def _decode_date(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise TypeError(f"Expected date or ISO str, got {type(value).__name__}")


def _decode_time(value: object) -> time:
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        return time.fromisoformat(value)
    raise TypeError(f"Expected time or ISO str, got {type(value).__name__}")


def _decode_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        try:
            dec = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid Decimal value: {value!r}") from exc
    else:
        raise TypeError(f"Expected Decimal, str, int, or float, got {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError(f"Expected finite Decimal, got {value!r}")
    return dec


_SCALAR_ENCODERS: frozendict[type[object], Callable[[object], _JsonScalar]] = frozendict(
    {
        bool: _encode_bool,
        int: _encode_int,
        float: _encode_float,
        str: _encode_str,
        UUID: _encode_uuid,
        datetime: _encode_datetime,
        date: _encode_date,
        time: _encode_time,
        Decimal: _encode_decimal,
    }
)

_SCALAR_DECODERS: frozendict[type[object], Callable[[object], object]] = frozendict(
    {
        bool: _encode_bool,
        int: _encode_int,
        float: _encode_float,
        str: _encode_str,
        UUID: _decode_uuid,
        datetime: _decode_datetime,
        date: _decode_date,
        time: _decode_time,
        Decimal: _decode_decimal,
    }
)


def _encode_tuple(args: tuple[object, ...], value: object) -> list[_JsonVal]:
    if not isinstance(value, tuple):
        raise TypeError(f"Expected tuple, got {type(value).__name__}")
    if len(args) == 2 and args[1] is Ellipsis:
        return [_encode_value(args[0], item) for item in value]
    if len(value) != len(args):
        raise ValueError(f"Expected tuple of length {len(args)}, got {len(value)}")
    return [_encode_value(elem_tp, item) for elem_tp, item in zip(args, value, strict=True)]


def _decode_tuple(args: tuple[object, ...], value: object) -> tuple[object, ...]:
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"Expected list or tuple, got {type(value).__name__}")
    if len(args) == 2 and args[1] is Ellipsis:
        return tuple(_decode_value(args[0], item) for item in value)
    if len(value) != len(args):
        raise ValueError(f"Expected tuple of length {len(args)}, got {len(value)}")
    return tuple(_decode_value(elem_tp, item) for elem_tp, item in zip(args, value, strict=True))


def _encode_dict(args: tuple[object, ...], value: object) -> dict[str, _JsonVal]:
    if len(args) != 2 or _unwrap_hint(args[0]) is not str:
        raise TypeError("JSONB dict fields require dict[str, V]")
    if not isinstance(value, dict):
        raise TypeError(f"Expected dict, got {type(value).__name__}")
    val_tp = args[1]
    out: dict[str, _JsonVal] = {}
    for k, v in value.items():
        if not isinstance(k, str):
            raise TypeError(f"Expected str dict key, got {type(k).__name__}")
        out[k] = _encode_value(val_tp, v)
    return out


def _decode_dict(args: tuple[object, ...], value: object) -> dict[str, object]:
    if len(args) != 2 or _unwrap_hint(args[0]) is not str:
        raise TypeError("JSONB dict fields require dict[str, V]")
    if not isinstance(value, dict):
        raise TypeError(f"Expected dict, got {type(value).__name__}")
    val_tp = args[1]
    out: dict[str, object] = {}
    for k, v in value.items():
        if not isinstance(k, str):
            raise TypeError(f"Expected str dict key, got {type(k).__name__}")
        out[k] = _decode_value(val_tp, v)
    return out


def _encode_container(origin: object, args: tuple[object, ...], value: object) -> _JsonVal:
    if origin is list:
        if len(args) != 1:
            raise TypeError("JSONB list fields require list[T]")
        if not isinstance(value, list):
            raise TypeError(f"Expected list, got {type(value).__name__}")
        return [_encode_value(args[0], item) for item in value]
    if origin is tuple:
        return _encode_tuple(args, value)
    if origin is dict:
        return _encode_dict(args, value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {origin!r}")


def _decode_container(origin: object, args: tuple[object, ...], value: object) -> object:
    if origin is list:
        if len(args) != 1:
            raise TypeError("JSONB list fields require list[T]")
        if not isinstance(value, list):
            raise TypeError(f"Expected list, got {type(value).__name__}")
        return [_decode_value(args[0], item) for item in value]
    if origin is tuple:
        return _decode_tuple(args, value)
    if origin is dict:
        return _decode_dict(args, value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {origin!r}")


def _encode_enum(tp: type[Enum], value: object) -> _JsonVal:
    if not isinstance(value, tp):
        raise TypeError(f"Expected {tp.__name__}, got {type(value).__name__}")
    return _encode_value(type(value.value), value.value)


def _decode_enum(tp: type[Enum], value: object) -> Enum:
    if isinstance(value, tp):
        return value
    if isinstance(value, bool) and issubclass(tp, int):
        raise TypeError(f"Expected {tp.__name__} int value, got bool")
    try:
        return tp(value)
    except ValueError:
        if isinstance(value, str):
            try:
                return tp(UUID(value))
            except ValueError:
                pass
        raise


def _encode_type(inner: type[object], value: object) -> _JsonVal:
    if (enc := _SCALAR_ENCODERS.get(inner)) is not None:
        return enc(value)
    if issubclass(inner, Enum):
        return _encode_enum(inner, value)
    if is_dataclass(inner):
        return _encode_dataclass(inner, value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {inner!r}")


def _decode_type(inner: type[object], value: object) -> object:
    if (dec := _SCALAR_DECODERS.get(inner)) is not None:
        return dec(value)
    if issubclass(inner, Enum):
        return _decode_enum(inner, value)
    if is_dataclass(inner):
        return _decode_dataclass(inner, value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {inner!r}")


def _encode_value(tp: object, value: object) -> _JsonVal:
    inner, is_opt = _unwrap_optional(tp)
    if value is None:
        if is_opt or inner is NoneType:
            return None
        raise TypeError(f"Expected {inner!r}, got None")
    if isinstance(inner, type):
        return _encode_type(inner, value)
    if (origin := get_origin(inner)) is not None:
        return _encode_container(origin, get_args(inner), value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {inner!r}")


def _decode_value(tp: object, value: object) -> object:
    inner, is_opt = _unwrap_optional(tp)
    if value is None:
        if is_opt or inner is NoneType:
            return None
        raise TypeError(f"Expected {inner!r}, got None")
    if isinstance(inner, type):
        return _decode_type(inner, value)
    if (origin := get_origin(inner)) is not None:
        return _decode_container(origin, get_args(inner), value)
    raise TypeError(f"Unsupported JSONB dataclass field type: {inner!r}")


def _encode_dataclass(dc_cls: type[object], value: object) -> dict[str, _JsonVal]:
    if not isinstance(value, dc_cls):
        raise TypeError(f"Expected {dc_cls.__name__}, got {type(value).__name__}")
    hints = get_type_hints(dc_cls, include_extras=True)
    return {
        f.name: _encode_value(hints[f.name], getattr(value, f.name))
        for f in fields(dc_cls)  # ty: ignore[invalid-argument-type]
    }


def _decode_dataclass(dc_cls: type[object], value: object) -> object:
    if not isinstance(value, dict):
        raise TypeError(f"Expected JSON object for {dc_cls.__name__}, got {type(value).__name__}")
    dc_fields = fields(dc_cls)  # ty: ignore[invalid-argument-type]
    extra = set(value) - {f.name for f in dc_fields}
    if extra:
        raise ValueError(f"Unknown field(s) for {dc_cls.__name__}: {sorted(extra)}")
    hints = get_type_hints(dc_cls, include_extras=True)
    kwargs: dict[str, object] = {}
    for f in dc_fields:
        if f.name in value:
            kwargs[f.name] = _decode_value(hints[f.name], value[f.name])
        elif f.default is MISSING and f.default_factory is MISSING:
            raise ValueError(f"Missing required field {f.name!r} for {dc_cls.__name__}")
    return dc_cls(**kwargs)


class _DataclassJsonbAdapter:
    """Zero-dependency stdlib `@dataclass` bind, hydration, and construction validator."""

    __slots__ = ("py_type",)

    def __init__(self, py_type: type[object]) -> None:
        self.py_type = py_type

    def validate_value(self, value: object) -> object:
        _encode_dataclass(self.py_type, value)
        return value

    def process_bind_param(self, value: object) -> dict[str, _JsonVal]:
        return _encode_dataclass(self.py_type, value)

    def process_result_value(self, value: object) -> object:
        raw: object = json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value
        return _decode_dataclass(self.py_type, raw)
