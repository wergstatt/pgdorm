"""Strict JSON deserialization helpers for `MigrationOp`."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import fields
from enum import StrEnum
from functools import cache
from types import UnionType
from typing import Protocol, get_args, get_type_hints, runtime_checkable

from pgdorm.migrate._catalog import MigrationError
from pgdorm.model import JsonValue

type _FieldDecoder = Callable[[Mapping[str, JsonValue]], object]


@runtime_checkable
class _FromDictClass(Protocol):
    def from_dict(self, data: Mapping[str, JsonValue]) -> object: ...


def req_str(data: Mapping[str, JsonValue], key: str) -> str:
    val = data.get(key)
    if not isinstance(val, str):
        raise MigrationError(f"Expected string for {key!r}, got {type(val).__name__}")
    return val


def opt_str(data: Mapping[str, JsonValue], key: str, *, default: str | None = None) -> str | None:
    if key not in data or data[key] is None:
        return default
    val = data[key]
    if not isinstance(val, str):
        raise MigrationError(f"Expected string or null for {key!r}, got {type(val).__name__}")
    return val


def req_str_default(data: Mapping[str, JsonValue], key: str, *, default: str) -> str:
    if key not in data or data[key] is None:
        return default
    return req_str(data, key)


def req_bool(data: Mapping[str, JsonValue], key: str, *, default: bool | None = None) -> bool:
    if key not in data:
        if default is not None:
            return default
        raise MigrationError(f"Missing required boolean field {key!r}")
    val = data[key]
    if not isinstance(val, bool):
        raise MigrationError(f"Expected boolean for {key!r}, got {type(val).__name__}")
    return val


def opt_bool(data: Mapping[str, JsonValue], key: str) -> bool | None:
    if key not in data or data[key] is None:
        return None
    val = data[key]
    if not isinstance(val, bool):
        raise MigrationError(f"Expected boolean or null for {key!r}, got {type(val).__name__}")
    return val


def req_int(data: Mapping[str, JsonValue], key: str) -> int:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise MigrationError(f"Expected integer for {key!r}, got {type(val).__name__}")
    return val


def opt_int(data: Mapping[str, JsonValue], key: str) -> int | None:
    if key not in data or data[key] is None:
        return None
    return req_int(data, key)


def req_mapping(data: Mapping[str, JsonValue], key: str) -> Mapping[str, JsonValue]:
    val = data.get(key)
    if not isinstance(val, Mapping):
        raise MigrationError(f"Expected object for {key!r}, got {type(val).__name__}")
    return val


def opt_mapping(data: Mapping[str, JsonValue], key: str) -> Mapping[str, JsonValue] | None:
    if key not in data or data[key] is None:
        return None
    return req_mapping(data, key)


def req_str_tuple(
    data: Mapping[str, JsonValue], key: str, *, default: tuple[str, ...] | None = None
) -> tuple[str, ...]:
    if key not in data:
        if default is not None:
            return default
        raise MigrationError(f"Missing required list field {key!r}")
    val = data[key]
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise MigrationError(f"Expected list of strings for {key!r}, got {type(val).__name__}")
    out: list[str] = []
    for item in val:
        if not isinstance(item, str):
            raise MigrationError(f"Expected string item in {key!r}, got {type(item).__name__}")
        out.append(item)
    return tuple(out)


def req_str_pairs(data: Mapping[str, JsonValue], key: str) -> tuple[tuple[str, str], ...]:
    val = data.get(key)
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise MigrationError(f"Expected list of [k, v] pairs for {key!r}, got {type(val).__name__}")
    out: list[tuple[str, str]] = []
    for item in val:
        if (
            not isinstance(item, Sequence)
            or isinstance(item, (str, bytes))
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            raise MigrationError(f"Expected 2-string pair in {key!r}, got {item!r}")
        out.append((item[0], item[1]))
    return tuple(out)


def req_enum[E: StrEnum](
    data: Mapping[str, JsonValue], key: str, enum_cls: type[E], *, default: E
) -> E:
    if key not in data or data[key] is None:
        return default
    raw = req_str(data, key)
    try:
        return enum_cls(raw)
    except ValueError as exc:
        raise MigrationError(f"Invalid {enum_cls.__name__} value for {key!r}: {raw!r}") from exc


def _unwrap_optional(ann: object) -> tuple[object, bool]:
    if isinstance(ann, UnionType):
        return get_args(ann)[0], True
    return ann, False


def _str_decoder(name: str, is_opt: bool, default: object) -> _FieldDecoder:
    if is_opt:
        return lambda d: opt_str(d, name)
    if isinstance(default, str):
        return lambda d: req_str_default(d, name, default=default)
    return lambda d: req_str(d, name)


def _scalar_decoder(name: str, base: object, is_opt: bool, default: object) -> _FieldDecoder | None:
    if base is str:
        return _str_decoder(name, is_opt, default)
    if base is bool:
        if is_opt:
            return lambda d: opt_bool(d, name)
        bool_default = default if isinstance(default, bool) else None
        return lambda d: req_bool(d, name, default=bool_default)
    if base is int:
        return (lambda d: opt_int(d, name)) if is_opt else (lambda d: req_int(d, name))
    return None


def _decoder_for_field(name: str, ann: object, default: object) -> _FieldDecoder:
    base, is_opt = _unwrap_optional(ann)
    if (scalar := _scalar_decoder(name, base, is_opt, default)) is not None:
        return scalar
    if base == tuple[str, ...]:
        tup_default: tuple[str, ...] | None = () if default == () else None
        return lambda d: req_str_tuple(d, name, default=tup_default)
    if base == tuple[tuple[str, str], ...]:
        return lambda d: req_str_pairs(d, name)
    if isinstance(base, type) and issubclass(base, StrEnum) and isinstance(default, base):
        return lambda d: req_enum(d, name, base, default=default)
    if isinstance(base, _FromDictClass):
        if is_opt:
            return lambda d: base.from_dict(m) if (m := opt_mapping(d, name)) is not None else None
        return lambda d: base.from_dict(req_mapping(d, name))
    raise TypeError(f"Unsupported op field {name!r}: {ann!r}")  # pragma: no cover


_EMPTY_DEFAULTS: frozendict[str, object] = frozendict()


@cache
def _field_decoders(cls: type[object]) -> tuple[tuple[str, _FieldDecoder], ...]:
    hints = get_type_hints(cls)
    defaults: Mapping[str, object] = getattr(cls, "_from_dict_defaults", _EMPTY_DEFAULTS)
    return tuple(
        (f.name, _decoder_for_field(f.name, hints[f.name], defaults.get(f.name, f.default)))
        for f in fields(cls)  # ty: ignore[invalid-argument-type]
    )


def decode_op_fields(cls: type[object], data: Mapping[str, JsonValue]) -> dict[str, object]:
    return {name: dec(data) for name, dec in _field_decoders(cls)}
