"""Typed PostgreSQL LISTEN/NOTIFY channels, codecs, and Notification value objects."""

import dataclasses
import importlib
import json
import types
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Annotated, TypeAliasType, Union, get_args, get_origin, get_type_hints, overload
from uuid import UUID

_MAX_NOTIFY_BYTES = 8000
_MAX_CHANNEL_BYTES = 63


@dataclass(frozen=True, kw_only=True, slots=True)
class Notification[T = str]:
    pid: int
    channel: str
    payload: T
    reconnected: bool = False


def _validate_channel_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("Channel name must be a non-empty string")
    if "\x00" in name:
        raise ValueError("Channel name must not contain NUL bytes")
    if len(name.encode("utf-8")) > _MAX_CHANNEL_BYTES:
        raise ValueError(f"Channel name exceeds {_MAX_CHANNEL_BYTES}-byte PostgreSQL limit")
    return name


def _is_pydantic_model_cls(tp: object) -> bool:
    return isinstance(tp, type) and hasattr(tp, "model_validate_json")


def _is_supported_payload_type(tp: object) -> bool:
    if tp is None or tp is str:
        return True
    if isinstance(tp, type) and (dataclasses.is_dataclass(tp) or _is_pydantic_model_cls(tp)):
        return True
    if isinstance(tp, TypeAliasType):
        return True
    origin = get_origin(tp)
    return origin in (Annotated, Union, types.UnionType)


def _json_default(obj: object) -> object:
    if isinstance(obj, (UUID, Decimal)):
        return str(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _check_notify_bytes(text: str) -> str:
    n_bytes = len(text.encode("utf-8"))
    if n_bytes > _MAX_NOTIFY_BYTES:
        raise ValueError(
            f"NOTIFY payload is {n_bytes} bytes, exceeding PostgreSQL's "
            f"{_MAX_NOTIFY_BYTES}-byte UTF-8 limit"
        )
    return text


def encode_notify_payload(payload: object) -> str:
    """Serialize a str, dataclass instance, or Pydantic model into a PG NOTIFY string."""
    if isinstance(payload, str):
        return _check_notify_bytes(payload)
    dump_fn = None if isinstance(payload, type) else getattr(payload, "model_dump_json", None)
    if callable(dump_fn):
        return _check_notify_bytes(str(dump_fn()))
    if dataclasses.is_dataclass(payload) and not isinstance(payload, type):
        raw = {f.name: getattr(payload, f.name) for f in dataclasses.fields(payload)}
        return _check_notify_bytes(
            json.dumps(raw, default=_json_default, ensure_ascii=False, separators=(",", ":"))
        )
    raise TypeError(
        "NOTIFY payload must be a str, dataclass instance, or Pydantic model instance, "
        f"got {type(payload).__name__}"
    )


def _coerce_dc_value(val: object, ann: object) -> object:
    if val is None:
        return None
    origin = get_origin(ann)
    if origin is Annotated:
        return _coerce_dc_value(val, get_args(ann)[0])
    if origin in (Union, types.UnionType):
        return _coerce_dc_union(val, get_args(ann))
    if isinstance(ann, type):
        return _coerce_dc_type(val, ann)
    return val


def _coerce_dc_union(val: object, members: tuple[object, ...]) -> object:
    non_none = [m for m in members if m is not type(None)]
    for member in non_none:
        if isinstance(member, type) and isinstance(val, member):
            return val
    for member in non_none:
        try:
            return _coerce_dc_value(val, member)
        except TypeError, ValueError:
            continue
    return val


_SCALAR_STR_COERCERS: dict[type[object], Callable[[str], object]] = {
    UUID: UUID,
    datetime: datetime.fromisoformat,
    date: date.fromisoformat,
    time: time.fromisoformat,
}


def _coerce_dc_type(val: object, tp: type[object]) -> object:
    if isinstance(val, tp):
        return val
    if dataclasses.is_dataclass(tp) and isinstance(val, dict):
        return _decode_dataclass_dict(tp, val)
    if issubclass(tp, Enum):
        return tp(val)
    if tp is Decimal and isinstance(val, (str, int, float)):
        return Decimal(str(val))
    fn = _SCALAR_STR_COERCERS.get(tp)
    if fn is not None and isinstance(val, str):
        return fn(val)
    return val


def _decode_dataclass_dict(cls: type[object], data: dict[str, object]) -> object:
    hints = get_type_hints(cls)
    kwargs: dict[str, object] = {}
    for f in dataclasses.fields(cls):  # ty: ignore[invalid-argument-type]
        if f.name in data:
            kwargs[f.name] = _coerce_dc_value(data[f.name], hints.get(f.name, object))
    return cls(**kwargs)


def _build_pydantic_decoder(schema: object) -> Callable[[str], object]:
    pydantic_mod = importlib.import_module("pydantic")
    adapter = pydantic_mod.TypeAdapter(schema)  # ty: ignore[invalid-type-form]
    return adapter.validate_json


def build_payload_decoder(into: object) -> Callable[[str], object]:
    """Build a decoder converting a PG NOTIFY string into `into` (zero eager pydantic import)."""
    if into is None or into is str:
        return lambda raw: raw
    if isinstance(into, type) and dataclasses.is_dataclass(into):

        def _dec_dc(raw: str) -> object:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise TypeError(
                    f"Expected JSON object payload for {into.__name__}, got {type(parsed).__name__}"
                )
            return _decode_dataclass_dict(into, parsed)

        return _dec_dc
    val_fn = getattr(into, "model_validate_json", None) if isinstance(into, type) else None
    if callable(val_fn):
        return val_fn
    if isinstance(into, TypeAliasType) or get_origin(into) in (
        Annotated,
        Union,
        types.UnionType,
    ):
        return _build_pydantic_decoder(into)
    raise TypeError(
        "listen(into=...) requires str, a dataclass type, a Pydantic BaseModel, "
        f"or a Pydantic-compatible Annotated/Union schema, got {into!r}"
    )


class Channel[T = str]:
    """Immutable typed PostgreSQL LISTEN/NOTIFY channel handle."""

    __slots__ = ("_name", "_payload_type", "_type_adapter")

    @overload
    def __init__(self: Channel[str], name: str) -> None: ...

    @overload
    def __init__(self, name: str, payload_type: type[T]) -> None: ...

    @overload
    def __init__(self: Channel[object], name: str, payload_type: object) -> None: ...

    def __init__(self, name: str, payload_type: object = str) -> None:
        valid_name = _validate_channel_name(name)
        if not _is_supported_payload_type(payload_type):
            raise TypeError(
                f"Channel payload_type must be str, a dataclass, Pydantic model, or "
                f"Annotated/Union type, got {payload_type!r}"
            )
        object.__setattr__(self, "_name", valid_name)
        object.__setattr__(self, "_payload_type", payload_type)
        object.__setattr__(self, "_type_adapter", None)

    @property
    def name(self) -> str:
        return self._name

    @property
    def payload_type(self) -> object:
        return self._payload_type

    def __setattr__(self, key: str, value: object) -> None:
        raise AttributeError(f"Channel is immutable; cannot set {key!r}")

    def __delattr__(self, key: str) -> None:
        raise AttributeError(f"Channel is immutable; cannot delete {key!r}")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Channel):
            return NotImplemented
        return self._name == other._name and self._payload_type == other._payload_type

    def __hash__(self) -> int:
        return hash((self._name, self._payload_type))

    def __repr__(self) -> str:
        return f"Channel({self._name!r}, {self._payload_type!r})"

    def build_decoder(self) -> Callable[[str], T]:
        return build_payload_decoder(self._payload_type)  # ty: ignore[invalid-explicit-return]

    def encode_payload(self, payload: object) -> str:
        pt = self._payload_type
        if pt is str:
            if not isinstance(payload, str):
                raise TypeError(f"Channel {self._name!r} expects str payload, got {payload!r}")
            return _check_notify_bytes(payload)
        if isinstance(pt, type) and dataclasses.is_dataclass(pt):
            if not isinstance(payload, pt):
                raise TypeError(
                    f"Channel {self._name!r} expects {pt.__name__} payload, "
                    f"got {type(payload).__name__}"
                )
            return encode_notify_payload(payload)
        if isinstance(pt, type) and _is_pydantic_model_cls(pt):
            if not isinstance(payload, pt):
                raise TypeError(
                    f"Channel {self._name!r} expects {pt.__name__} payload, "
                    f"got {type(payload).__name__}"
                )
            return encode_notify_payload(payload)
        adapter = self._type_adapter
        if adapter is None:
            pydantic_mod = importlib.import_module("pydantic")
            adapter = pydantic_mod.TypeAdapter(pt)
            object.__setattr__(self, "_type_adapter", adapter)
        validated = adapter.validate_python(payload)
        return _check_notify_bytes(adapter.dump_json(validated).decode("utf-8"))


def resolve_notify(channel: str | Channel[object], payload: object) -> tuple[str, str]:
    if isinstance(channel, Channel):
        return channel.name, channel.encode_payload(payload)
    return _validate_channel_name(channel), encode_notify_payload(payload)


def resolve_listen(
    channel: str | Channel[object],
    extra_channels: tuple[str, ...],
    into: object,
) -> tuple[list[str], Callable[[str], object]]:
    if isinstance(channel, Channel):
        if extra_channels:
            raise TypeError("listen() accepts a single typed Channel without extra channels")
        if into is not None:
            raise TypeError("do not pass into= when passing a typed Channel to listen()")
        return [channel.name], channel.build_decoder()
    names = [_validate_channel_name(channel), *(_validate_channel_name(c) for c in extra_channels)]
    return names, build_payload_decoder(into)
