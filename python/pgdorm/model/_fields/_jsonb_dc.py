"""Zero-dependency strict stdlib `@dataclass` JSONB bind/result adapter."""

import dataclasses
import json
import math
import types
from collections.abc import Callable, Sequence
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, TypeVar, Union, get_args, get_origin, get_type_hints
from uuid import UUID

from pgdorm.model._expr import TypeDecorator, unwrap_type_aliases


def strip_ann(tp: object) -> object:
    cur = unwrap_type_aliases(tp)
    while get_origin(cur) is Annotated:
        cur = unwrap_type_aliases(get_args(cur)[0])
    return cur


def _unwrap_optional_dc(ann: object, field_name: str) -> tuple[object, bool]:
    origin = get_origin(ann)
    if origin is Union or origin is types.UnionType:
        args = get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and type(None) in args:
            return non_none[0], True
        raise TypeError(f"Unsupported union annotation {ann!r} on field {field_name!r}")
    return ann, False


def _enc_bool(val: object, fname: str) -> bool:
    if not isinstance(val, bool):
        raise TypeError(f"Field {fname!r} expects bool, got {type(val).__name__}")
    return val


def _enc_int(val: object, fname: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Field {fname!r} expects int, got {type(val).__name__}")
    return val


def _enc_float(val: object, fname: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Field {fname!r} expects float, got {type(val).__name__}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Field {fname!r} float must be finite, got {val!r}")
    return fval


def _enc_str(val: object, fname: str) -> str:
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects str, got {type(val).__name__}")
    return val


def _enc_uuid(val: object, fname: str) -> str:
    if not isinstance(val, UUID):
        raise TypeError(f"Field {fname!r} expects UUID, got {type(val).__name__}")
    return str(val)


def _enc_datetime(val: object, fname: str) -> str:
    if not isinstance(val, datetime):
        raise TypeError(f"Field {fname!r} expects datetime, got {type(val).__name__}")
    return val.isoformat()


def _enc_date(val: object, fname: str) -> str:
    if isinstance(val, datetime) or not isinstance(val, date):
        raise TypeError(f"Field {fname!r} expects date, got {type(val).__name__}")
    return val.isoformat()


def _enc_time(val: object, fname: str) -> str:
    if not isinstance(val, time):
        raise TypeError(f"Field {fname!r} expects time, got {type(val).__name__}")
    return val.isoformat()


def _enc_decimal(val: object, fname: str) -> str:
    if not isinstance(val, Decimal):
        raise TypeError(f"Field {fname!r} expects Decimal, got {type(val).__name__}")
    if not val.is_finite():
        raise ValueError(f"Field {fname!r} Decimal must be finite, got {val!r}")
    return str(val)


_SCALAR_ENCODERS: dict[object, Callable[[object, str], object]] = {
    bool: _enc_bool,
    int: _enc_int,
    float: _enc_float,
    str: _enc_str,
    UUID: _enc_uuid,
    datetime: _enc_datetime,
    date: _enc_date,
    time: _enc_time,
    Decimal: _enc_decimal,
}


def _dec_bool(val: object, fname: str) -> bool:
    if not isinstance(val, bool):
        raise TypeError(f"Field {fname!r} expects bool, got {type(val).__name__}")
    return val


def _dec_int(val: object, fname: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Field {fname!r} expects int, got {type(val).__name__}")
    return val


def _dec_float(val: object, fname: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Field {fname!r} expects float, got {type(val).__name__}")
    return float(val)


def _dec_str(val: object, fname: str) -> str:
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects str, got {type(val).__name__}")
    return val


def _dec_uuid(val: object, fname: str) -> UUID:
    if isinstance(val, UUID):
        return val
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects UUID or str, got {type(val).__name__}")
    return UUID(val)


def _dec_datetime(val: object, fname: str) -> datetime:
    if isinstance(val, datetime):
        return val
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects datetime or str, got {type(val).__name__}")
    return datetime.fromisoformat(val)


def _dec_date(val: object, fname: str) -> date:
    if isinstance(val, datetime):
        raise TypeError(f"Field {fname!r} expects date, not datetime")
    if isinstance(val, date):
        return val
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects date or str, got {type(val).__name__}")
    return date.fromisoformat(val)


def _dec_time(val: object, fname: str) -> time:
    if isinstance(val, time):
        return val
    if not isinstance(val, str):
        raise TypeError(f"Field {fname!r} expects time or str, got {type(val).__name__}")
    return time.fromisoformat(val)


def _dec_decimal(val: object, fname: str) -> Decimal:
    if isinstance(val, bool):
        raise TypeError(f"Field {fname!r} expects Decimal, not bool")
    if isinstance(val, Decimal):
        dec = val
    elif isinstance(val, (int, float, str)):
        try:
            dec = Decimal(str(val))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid Decimal value {val!r} for field {fname!r}") from exc
    else:
        raise TypeError(f"Field {fname!r} expects Decimal, got {type(val).__name__}")
    if not dec.is_finite():
        raise ValueError(f"Field {fname!r} Decimal must be finite, got {val!r}")
    return dec


_SCALAR_DECODERS: dict[object, Callable[[object, str], object]] = {
    bool: _dec_bool,
    int: _dec_int,
    float: _dec_float,
    str: _dec_str,
    UUID: _dec_uuid,
    datetime: _dec_datetime,
    date: _dec_date,
    time: _dec_time,
    Decimal: _dec_decimal,
}


def _encode_dc_enum_or_nested(val: object, ann: type[object], fname: str) -> object:
    if issubclass(ann, Enum):
        if not isinstance(val, ann):
            raise TypeError(f"Field {fname!r} expects {ann.__name__}, got {type(val).__name__}")
        return str(val.value) if isinstance(val.value, UUID) else val.value
    if dataclasses.is_dataclass(ann):
        if not isinstance(val, ann):
            raise TypeError(
                f"Expected {ann.__name__} for field {fname!r}, got {type(val).__name__}"
            )
        return _DataclassJsonbAdapter(ann).process_bind_param(val)
    raise TypeError(f"Unsupported dataclass JSONB field type {ann!r} on {fname!r}")


def _encode_dc_value(val: object, ann: object, fname: str) -> object:
    ann, is_opt = _unwrap_optional_dc(strip_ann(ann), fname)
    if is_opt and val is None:
        return None
    if ann is type(None):
        if val is not None:
            raise TypeError(f"Field {fname!r} expects None, got {type(val).__name__}")
        return None
    if isinstance(ann, TypeVar):
        raise TypeError(f"Unsupported TypeVar annotation on field {fname!r}")
    if val is None:
        raise TypeError(f"Field {fname!r} cannot be None")
    origin = get_origin(ann)
    if origin is not None:
        return _encode_dc_container(val, ann, origin, fname)
    enc = _SCALAR_ENCODERS.get(ann)
    if enc is not None:
        return enc(val, fname)
    if isinstance(ann, type):
        return _encode_dc_enum_or_nested(val, ann, fname)
    raise TypeError(f"Unsupported dataclass JSONB field type {ann!r} on {fname!r}")


def _encode_dc_list(val: object, args: tuple[object, ...], fname: str) -> list[object]:
    if len(args) != 1:
        raise TypeError(f"Bare list annotation unsupported on field {fname!r}")
    if not isinstance(val, list):
        raise TypeError(f"Field {fname!r} expects list, got {type(val).__name__}")
    return [_encode_dc_value(x, args[0], fname) for x in val]


def _encode_dc_tuple(val: object, args: tuple[object, ...], fname: str) -> list[object]:
    if not isinstance(val, tuple):
        raise TypeError(f"Field {fname!r} expects tuple, got {type(val).__name__}")
    if len(args) == 2 and args[1] is Ellipsis:
        return [_encode_dc_value(x, args[0], fname) for x in val]
    if len(val) != len(args):
        raise ValueError(f"Field {fname!r} expects tuple of length {len(args)}, got {len(val)}")
    return [_encode_dc_value(x, t, fname) for x, t in zip(val, args, strict=True)]


def _encode_dc_dict(val: object, args: tuple[object, ...], fname: str) -> dict[str, object]:
    if len(args) != 2 or args[0] is not str:
        raise TypeError(f"JSONB dict keys must be str on field {fname!r}")
    if not isinstance(val, dict):
        raise TypeError(f"Field {fname!r} expects dict, got {type(val).__name__}")
    if any(not isinstance(k, str) for k in val):
        raise TypeError(f"JSONB dict keys must be str on field {fname!r}")
    return {k: _encode_dc_value(v, args[1], fname) for k, v in val.items()}


def _encode_dc_container(val: object, ann: object, origin: object, fname: str) -> object:
    args = get_args(ann)
    if origin is list:
        return _encode_dc_list(val, args, fname)
    if origin is tuple:
        return _encode_dc_tuple(val, args, fname)
    if origin is dict:
        return _encode_dc_dict(val, args, fname)
    raise TypeError(f"Unsupported container annotation {ann!r} on field {fname!r}")


def _decode_dc_enum_or_nested(val: object, ann: type[object], fname: str) -> object:
    if issubclass(ann, Enum):
        return _decode_enum(val, ann, fname)
    if dataclasses.is_dataclass(ann):
        return (
            val if isinstance(val, ann) else _DataclassJsonbAdapter(ann).process_result_value(val)
        )
    raise TypeError(f"Unsupported dataclass JSONB field type {ann!r} on {fname!r}")


def _decode_dc_value(val: object, ann: object, fname: str) -> object:
    ann, is_opt = _unwrap_optional_dc(strip_ann(ann), fname)
    if is_opt and val is None:
        return None
    if ann is type(None):
        if val is not None:
            raise TypeError(f"Field {fname!r} expects None, got {type(val).__name__}")
        return None
    if isinstance(ann, TypeVar):
        raise TypeError(f"Unsupported TypeVar annotation on field {fname!r}")
    if val is None:
        raise TypeError(f"Field {fname!r} cannot be None")
    origin = get_origin(ann)
    if origin is not None:
        return _decode_dc_container(val, ann, origin, fname)
    dec = _SCALAR_DECODERS.get(ann)
    if dec is not None:
        return dec(val, fname)
    if isinstance(ann, type):
        return _decode_dc_enum_or_nested(val, ann, fname)
    raise TypeError(f"Unsupported dataclass JSONB field type {ann!r} on {fname!r}")


def _decode_enum(val: object, ann: type[Enum], fname: str) -> Enum:
    if isinstance(val, ann):
        return val
    if isinstance(val, bool):
        raise TypeError(f"Field {fname!r} expects {ann.__name__}, not bool")
    sample = next(iter(ann)).value
    if isinstance(sample, UUID) and isinstance(val, str):
        return ann(UUID(val))
    return ann(val)


def _decode_dc_list(val: object, args: tuple[object, ...], fname: str) -> list[object]:
    if len(args) != 1:
        raise TypeError(f"Bare list annotation unsupported on field {fname!r}")
    if not isinstance(val, list):
        raise TypeError(f"Field {fname!r} expects list, got {type(val).__name__}")
    return [_decode_dc_value(x, args[0], fname) for x in val]


def _decode_dc_tuple(val: object, args: tuple[object, ...], fname: str) -> tuple[object, ...]:
    if isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        raise TypeError(f"Field {fname!r} expects sequence for tuple, got {type(val).__name__}")
    if len(args) == 2 and args[1] is Ellipsis:
        return tuple(_decode_dc_value(x, args[0], fname) for x in val)
    if len(val) != len(args):
        raise ValueError(f"Field {fname!r} expects sequence of length {len(args)}, got {len(val)}")
    return tuple(_decode_dc_value(x, t, fname) for x, t in zip(val, args, strict=True))


def _decode_dc_dict(val: object, args: tuple[object, ...], fname: str) -> dict[str, object]:
    if len(args) != 2 or args[0] is not str:
        raise TypeError(f"JSONB dict keys must be str on field {fname!r}")
    if not isinstance(val, dict):
        raise TypeError(f"Field {fname!r} expects dict, got {type(val).__name__}")
    if any(not isinstance(k, str) for k in val):
        raise TypeError(f"JSONB dict keys must be str on field {fname!r}")
    return {k: _decode_dc_value(v, args[1], fname) for k, v in val.items()}


def _decode_dc_container(val: object, ann: object, origin: object, fname: str) -> object:
    args = get_args(ann)
    if origin is list:
        return _decode_dc_list(val, args, fname)
    if origin is tuple:
        return _decode_dc_tuple(val, args, fname)
    if origin is dict:
        return _decode_dc_dict(val, args, fname)
    raise TypeError(f"Unsupported container annotation {ann!r} on field {fname!r}")


class _DataclassJsonbAdapter(TypeDecorator[object, object]):
    """Zero-dependency strict dataclass JSONB bind/result adapter."""

    impl = "jsonb"

    def __init__(self, dc_cls: type[object]) -> None:
        self._cls = dc_cls
        self._fields = dataclasses.fields(dc_cls)  # ty: ignore[invalid-argument-type]
        self._hints = get_type_hints(dc_cls, include_extras=True)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _DataclassJsonbAdapter) and self._cls is other._cls

    def __hash__(self) -> int:
        return hash((_DataclassJsonbAdapter, self._cls))

    def validate_value(self, value: object) -> object:
        if not isinstance(value, self._cls):
            raise TypeError(f"Expected {self._cls.__name__}, got {type(value).__name__}")
        return value

    def process_bind_param(self, value: object) -> dict[str, object]:
        if not isinstance(value, self._cls):
            raise TypeError(f"Expected {self._cls.__name__}, got {type(value).__name__}")
        return {
            f.name: _encode_dc_value(getattr(value, f.name), self._hints[f.name], f.name)
            for f in self._fields
        }

    def process_result_value(self, value: object) -> object:
        if isinstance(value, self._cls):
            return value
        if isinstance(value, (str, bytes)):
            value = json.loads(value)
        if not isinstance(value, dict):
            raise TypeError(
                f"Expected JSON object for {self._cls.__name__}, got {type(value).__name__}"
            )
        known = {f.name for f in self._fields}
        extra = set(value) - known
        if extra:
            raise ValueError(f"Unknown field(s) {sorted(extra)} for {self._cls.__name__}")
        kwargs: dict[str, object] = {}
        for f in self._fields:
            if f.name in value:
                kwargs[f.name] = _decode_dc_value(value[f.name], self._hints[f.name], f.name)
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise ValueError(f"Missing required field {f.name!r} for {self._cls.__name__}")
        return self._cls(**kwargs)


__all__ = ["_DataclassJsonbAdapter", "strip_ann"]
