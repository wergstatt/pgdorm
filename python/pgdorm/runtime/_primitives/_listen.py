"""Typed PostgreSQL LISTEN/NOTIFY channels, codecs, and Notification value objects."""

import dataclasses
import sys
import types
from collections.abc import Callable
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

from pgdorm.model import build_type_adapter


class _NotifyAdapterProto(Protocol):
    def validate_python(self, value: object, /) -> object: ...
    def validate_json(self, value: str | bytes | bytearray, /) -> object: ...
    def dump_json(self, value: object, /) -> bytes: ...


_MAX_NOTIFY_BYTES = 8000
_MAX_CHANNEL_BYTES = 63


@dataclass(frozen=True, kw_only=True, slots=True)
class Notification[T = str]:
    pid: int
    channel: str
    payload: T
    reconnected: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ListenGap:
    """Emitted immediately after a listener reconnects and re-subscribes to its channels."""

    channels: tuple[str, ...]


def validate_channel_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("Channel name must be a non-empty string")
    if "\x00" in name:
        raise ValueError("Channel name must not contain NUL bytes")
    if len(name.encode("utf-8")) > _MAX_CHANNEL_BYTES:
        raise ValueError(f"Channel name exceeds {_MAX_CHANNEL_BYTES}-byte PostgreSQL limit")
    return name


@lru_cache(maxsize=256)
def _cached_type_adapter(schema: object) -> _NotifyAdapterProto:
    return build_type_adapter(schema)


def _is_pydantic_cls(tp: object) -> bool:
    if not isinstance(tp, type) or (
        "pydantic" not in sys.modules and not hasattr(tp, "__pydantic_fields__")
    ):
        return False
    from pydantic import BaseModel  # noqa: PLC0415

    return issubclass(tp, BaseModel)


def _is_supported_payload_type(tp: object) -> bool:
    if tp is None or tp is str or isinstance(tp, TypeAliasType):
        return True
    if isinstance(tp, type) and (
        dataclasses.is_dataclass(tp) or is_typeddict(tp) or _is_pydantic_cls(tp)
    ):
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
    if "pydantic" in sys.modules:
        from pydantic import BaseModel  # noqa: PLC0415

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
    if _is_pydantic_cls(into):
        from pydantic import BaseModel  # noqa: PLC0415

        assert isinstance(into, type) and issubclass(into, BaseModel)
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
        valid_name = validate_channel_name(name)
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
        if isinstance(pt, type) and (dataclasses.is_dataclass(pt) or _is_pydantic_cls(pt)):
            if not isinstance(payload, pt):
                raise TypeError(
                    f"Channel {self._name!r} expects {pt.__name__} payload, "
                    f"got {type(payload).__name__}"
                )
            return encode_notify_payload(payload)
        adapter = _cached_type_adapter(pt)
        validated = adapter.validate_python(payload)
        return _check_notify_bytes(adapter.dump_json(validated).decode("utf-8"))


def require_channel(channel: object, *, method: str) -> Channel[object]:
    """Ensure a `Channel` handle was passed (bare string channel names are forbidden)."""
    if not isinstance(channel, Channel):
        raise TypeError(
            f"{method}() requires a typed pgd.Channel instance, got {type(channel).__name__}; "
            "declare pgd.Channel('name') instead"
        )
    return channel


def resolve_notify(channel: object, payload: object) -> tuple[str, str]:
    ch = require_channel(channel, method="notify")
    return ch.name, ch.encode_payload(payload)


@overload
def resolve_listen[T](
    channel: Channel[T],
    extra_channels: tuple[Channel[T], ...],
) -> tuple[list[str], dict[str, Callable[[str], T]]]: ...


@overload
def resolve_listen(
    channel: object,
    extra_channels: tuple[object, ...],
) -> tuple[list[str], dict[str, Callable[[str], object]]]: ...


def resolve_listen(
    channel: object,
    extra_channels: tuple[object, ...],
) -> tuple[list[str], dict[str, Callable[[str], object]]]:
    names: list[str] = []
    decoders: dict[str, Callable[[str], object]] = {}
    seen_types: dict[str, object] = {}
    for raw_ch in (channel, *extra_channels):
        ch = require_channel(raw_ch, method="listen")
        if ch.name in seen_types:
            if seen_types[ch.name] != ch.payload_type:
                raise ValueError(
                    f"Conflicting payload_type for channel {ch.name!r} in listen(): "
                    f"{seen_types[ch.name]!r} vs {ch.payload_type!r}"
                )
            continue
        seen_types[ch.name] = ch.payload_type
        names.append(ch.name)
        decoders[ch.name] = ch.build_decoder()
    return names, decoders
