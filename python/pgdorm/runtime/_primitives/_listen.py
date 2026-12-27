"""Typed PostgreSQL LISTEN/NOTIFY channels, codecs, and Notification value objects."""

import dataclasses
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import (
    Annotated,
    Protocol,
    TypeAliasType,
    Union,
    cast,
    get_origin,
    is_typeddict,
    overload,
)

from pydantic import BaseModel, TypeAdapter

from pgdorm.model import build_type_adapter

_MAX_NOTIFY_BYTES = 8000
_MAX_CHANNEL_BYTES = 63


class _DataclassLike(Protocol):
    @property
    def __dataclass_fields__(self) -> Mapping[str, object]: ...


type NotifyPayload = str | BaseModel | _DataclassLike


@dataclass(frozen=True, kw_only=True, slots=True)
class Notification[T = str]:
    pid: int
    channel: str
    payload: T
    reconnected: bool = False


def validate_channel_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("Channel name must be a non-empty string")
    if "\x00" in name:
        raise ValueError("Channel name must not contain NUL bytes")
    if len(name.encode("utf-8")) > _MAX_CHANNEL_BYTES:
        raise ValueError(f"Channel name exceeds {_MAX_CHANNEL_BYTES}-byte PostgreSQL limit")
    return name


_validate_channel_name = validate_channel_name


@lru_cache(maxsize=256)
def _cached_type_adapter(schema: object) -> TypeAdapter[object]:
    return build_type_adapter(schema)


def _is_supported_payload_type(tp: object) -> bool:
    if tp is None or tp is str:
        return True
    if isinstance(tp, type) and (
        dataclasses.is_dataclass(tp) or is_typeddict(tp) or issubclass(tp, BaseModel)
    ):
        return True
    if isinstance(tp, TypeAliasType):
        return True
    return get_origin(tp) in (Annotated, Union, types.UnionType)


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
    if isinstance(payload, BaseModel):
        return _check_notify_bytes(payload.model_dump_json())
    if dataclasses.is_dataclass(payload) and not isinstance(payload, type):
        adapter = _cached_type_adapter(type(payload))
        return _check_notify_bytes(adapter.dump_json(payload).decode("utf-8"))
    raise TypeError(
        "NOTIFY payload must be a str, dataclass instance, or Pydantic model instance, "
        f"got {type(payload).__name__}"
    )


def build_payload_decoder(into: object) -> Callable[[str], object]:
    """Build a decoder converting a PG NOTIFY string into `into` via `pydantic.TypeAdapter`."""
    if into is None or into is str:
        return lambda raw: raw
    if isinstance(into, type) and issubclass(into, BaseModel):
        return into.model_validate_json
    if _is_supported_payload_type(into):
        return _cached_type_adapter(into).validate_json
    raise TypeError(
        "listen(into=...) requires str, a dataclass type, a TypedDict, a Pydantic BaseModel, "
        f"or a Pydantic-compatible Annotated/Union schema, got {into!r}"
    )


class Channel[T = str]:
    """Immutable typed PostgreSQL LISTEN/NOTIFY channel handle."""

    __slots__ = ("_name", "_payload_type")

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
                f"Channel payload_type must be str, a dataclass, TypedDict, Pydantic model, or "
                f"Annotated/Union type, got {payload_type!r}"
            )
        object.__setattr__(self, "_name", valid_name)
        object.__setattr__(self, "_payload_type", payload_type)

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
        # typing-boundary: payload decoder produces Channel[T] payload values
        return cast("Callable[[str], T]", build_payload_decoder(self._payload_type))

    def encode_payload(self, payload: object) -> str:
        pt = self._payload_type
        if pt is str:
            if not isinstance(payload, str):
                raise TypeError(f"Channel {self._name!r} expects str payload, got {payload!r}")
            return _check_notify_bytes(payload)
        if isinstance(pt, type) and (dataclasses.is_dataclass(pt) or issubclass(pt, BaseModel)):
            if not isinstance(payload, pt):
                raise TypeError(
                    f"Channel {self._name!r} expects {pt.__name__} payload, "
                    f"got {type(payload).__name__}"
                )
            return encode_notify_payload(payload)
        adapter = _cached_type_adapter(pt)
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
