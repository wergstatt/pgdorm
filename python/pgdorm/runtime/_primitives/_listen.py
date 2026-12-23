import inspect
import json
import types
import typing
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import Field, dataclass, is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import NoReturn, Protocol, TypeIs, overload
from uuid import UUID

lazy from pydantic import TypeAdapter

from pgdorm._pgdorm import RustListener
from pgdorm.model import dump_json
from pgdorm.runtime._primitives._timeout import normalize_timeout_seconds

_PG_NOTIFY_MAX_BYTES = 8000
_PG_CHANNEL_MAX_BYTES = 63

_STR_PARSERS: frozendict[type[object], Callable[[str], object]] = frozendict(
    {
        UUID: UUID,
        datetime: datetime.fromisoformat,
        date: date.fromisoformat,
        time: time.fromisoformat,
    }
)


class _ModelDumpableProto(Protocol):
    def model_dump(self, *, mode: str = ...) -> object: ...


class _DataclassProto(Protocol):
    @property
    def __dataclass_fields__(self) -> Mapping[str, object]: ...


type NotifyPayload = str | _ModelDumpableProto | _DataclassProto


def _check_notify_size(encoded: str) -> str:
    byte_len = len(encoded.encode("utf-8"))
    if byte_len > _PG_NOTIFY_MAX_BYTES:
        raise ValueError(
            f"NOTIFY payload exceeds PostgreSQL's {_PG_NOTIFY_MAX_BYTES}-byte UTF-8 limit "
            f"({byte_len} bytes)."
        )
    return encoded


def validate_channel_name(name: str) -> str:
    """Validate a PostgreSQL `LISTEN`/`NOTIFY` channel identifier (1-63 UTF-8 bytes, no NUL)."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"Channel name must be a non-empty str, got {name!r}")
    if "\0" in name:
        raise ValueError("Channel name cannot contain NUL bytes")
    byte_len = len(name.encode("utf-8"))
    if byte_len > _PG_CHANNEL_MAX_BYTES:
        raise ValueError(
            f"Channel name exceeds PostgreSQL's {_PG_CHANNEL_MAX_BYTES}-byte UTF-8 limit "
            f"({byte_len} bytes)."
        )
    return name


def encode_notify_payload(payload: NotifyPayload) -> str:
    """Encode a `NOTIFY` payload (`str`, `@dataclass`, or Pydantic model) within 8000 bytes."""
    if isinstance(payload, str):
        encoded = payload
    elif not isinstance(payload, type) and (
        is_dataclass(payload) or callable(getattr(payload, "model_dump", None))
    ):
        encoded = dump_json(payload)
    else:
        raise TypeError(
            "notify() payload must be a str, dataclass instance, or Pydantic model, "
            f"got {type(payload).__name__}"
        )
    return _check_notify_size(encoded)


def _unwrap_optional(hint: object) -> object:
    if typing.get_origin(hint) in (types.UnionType, typing.Union):
        non_none = [arg for arg in typing.get_args(hint) if arg is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return hint


def _coerce_dataclass_value(val: object, hint: object) -> object:
    if val is None:
        return None
    target = _unwrap_optional(hint)
    if isinstance(val, str) and isinstance(target, type) and (parser := _STR_PARSERS.get(target)):
        return parser(val)
    if target is Decimal and isinstance(val, (str, int, float)):
        return Decimal(str(val))
    if isinstance(target, type) and issubclass(target, Enum):
        return target(val)
    if isinstance(target, type) and is_dataclass(target) and isinstance(val, Mapping):
        return _decode_dataclass_dict(target, val)
    return val


def _decode_dataclass_dict[T](cls: type[T], data: Mapping[str, object]) -> T:
    hints = inspect.get_annotations(cls, eval_str=True)
    dc_fields: Mapping[str, Field[object]] = getattr(cls, "__dataclass_fields__", {})
    kwargs = {
        name: _coerce_dataclass_value(data[name], hints.get(name))
        for name, f in dc_fields.items()
        if f.init and name in data
    }
    return cls(**kwargs)


def _decode_dataclass_json[T](cls: type[T], raw: str) -> T:
    parsed: object = json.loads(raw)
    if not isinstance(parsed, Mapping):
        raise TypeError(
            f"Expected JSON object payload for dataclass {cls.__name__}, "
            f"got {type(parsed).__name__}"
        )
    return _decode_dataclass_dict(cls, parsed)


def _is_pydantic_model(cls: object) -> bool:
    return isinstance(cls, type) and isinstance(getattr(cls, "model_fields", None), Mapping)


def _is_dataclass_type(cls: object) -> TypeIs[type[object]]:
    return isinstance(cls, type) and isinstance(getattr(cls, "__dataclass_fields__", None), Mapping)


def _unwrap_schema(schema: object) -> object:
    cur = schema
    while True:
        if isinstance(cur, typing.TypeAliasType):
            cur = cur.__value__
        elif typing.get_origin(cur) is typing.Annotated:
            cur = typing.get_args(cur)[0]
        else:
            return cur


def _is_pydantic_schema(schema: object) -> bool:
    unwrapped = _unwrap_schema(schema)
    if _is_pydantic_model(unwrapped):
        return True
    if typing.get_origin(unwrapped) in (types.UnionType, typing.Union):
        args = typing.get_args(unwrapped)
        return bool(args) and all(
            _is_pydantic_model(arm) or _is_dataclass_type(arm)
            for arm in (_unwrap_schema(a) for a in args)
        )
    return schema is not unwrapped and _is_dataclass_type(unwrapped)


def _identity_str(raw: str) -> str:
    return raw


class _TypeAdapterProto(Protocol):
    def validate_json(self, data: str | bytes | bytearray, /) -> object: ...
    def validate_python(self, obj: object, /) -> object: ...
    def dump_json(self, instance: object, /) -> bytes: ...


def _make_type_adapter(schema: object) -> _TypeAdapterProto:
    return TypeAdapter(schema)  # ty: ignore[invalid-type-form]


class Channel[T = str]:
    """Typed PostgreSQL `LISTEN`/`NOTIFY` descriptor binding channel name and payload schema."""

    __slots__ = ("_adapter", "name", "payload_type")
    name: str
    payload_type: object
    _adapter: _TypeAdapterProto | None

    @overload
    def __init__(self: Channel[str], name: str, payload_type: type[str] = str) -> None: ...

    @overload
    def __init__(self, name: str, payload_type: type[T]) -> None: ...

    @overload
    def __init__(self, name: str, payload_type: object) -> None: ...

    def __init__(self, name: str, payload_type: object = str) -> None:
        validate_channel_name(name)
        if not (
            payload_type is str
            or _is_dataclass_type(payload_type)
            or _is_pydantic_schema(payload_type)
        ):
            raise TypeError(
                "Channel payload_type must be str, a dataclass, a Pydantic model, "
                f"or a Union/Annotated schema, got {payload_type!r}"
            )
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "payload_type", payload_type)
        object.__setattr__(self, "_adapter", None)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError(f"Channel is immutable; cannot assign {name!r}")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"Channel is immutable; cannot delete {name!r}")

    def __repr__(self) -> str:
        return f"Channel({self.name!r}, {self.payload_type!r})"

    __hash__ = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Channel):
            return NotImplemented
        return self.name == other.name and self.payload_type == other.payload_type

    def _get_adapter(self) -> _TypeAdapterProto:
        if self._adapter is None:
            object.__setattr__(self, "_adapter", _make_type_adapter(self.payload_type))
        assert self._adapter is not None
        return self._adapter

    def encode_payload(self, payload: object) -> str:
        """Validate `payload` against this channel's schema and encode within 8000 UTF-8 bytes."""
        schema = self.payload_type
        if schema is str:
            if not isinstance(payload, str):
                raise TypeError(
                    f"Channel {self.name!r} expects str payload, got {type(payload).__name__}"
                )
            return _check_notify_size(payload)
        if _is_dataclass_type(schema):
            if not isinstance(payload, schema):
                raise TypeError(
                    f"Channel {self.name!r} expects {schema.__name__} payload, "
                    f"got {type(payload).__name__}"
                )
            return _check_notify_size(dump_json(payload))
        adapter = self._get_adapter()
        validated = adapter.validate_python(payload)
        return _check_notify_size(adapter.dump_json(validated).decode("utf-8"))

    def build_decoder(self) -> Callable[[str], object]:
        if self.payload_type is str or _is_dataclass_type(self.payload_type):
            return build_payload_decoder(self.payload_type)
        return self._get_adapter().validate_json


def resolve_notify(channel: str | Channel[object], payload: object) -> tuple[str, str]:
    """Validate and encode a `notify(channel, payload)` call for `str` or typed `Channel`."""
    if isinstance(channel, Channel):
        return channel.name, channel.encode_payload(payload)
    validate_channel_name(channel)
    return channel, encode_notify_payload(payload)  # ty: ignore[invalid-argument-type]


def resolve_listen(
    channel: str | Channel[object],
    extra_channels: tuple[str, ...],
    into: object,
) -> tuple[list[str], Callable[[str], object]]:
    """Resolve `listen(...)` target channel names and payload decoder."""
    if isinstance(channel, Channel):
        if extra_channels:
            raise TypeError(
                "listen(Channel) accepts a single typed Channel; "
                "pass str names for multi-channel listeners"
            )
        if into is not None:
            raise TypeError("listen(Channel) already declares its payload type; do not pass into=")
        return [channel.name], channel.build_decoder()
    names = [validate_channel_name(ch) for ch in (channel, *extra_channels)]
    return names, build_payload_decoder(into)


@overload
def build_payload_decoder(into: None) -> Callable[[str], str]: ...


@overload
def build_payload_decoder[T](into: type[T]) -> Callable[[str], T]: ...


@overload
def build_payload_decoder(into: object) -> Callable[[str], object]: ...


def build_payload_decoder(into: object) -> Callable[[str], object]:
    """Build a lazy decoder turning raw PostgreSQL `NOTIFY` text payloads into `T`."""
    if into is None or into is str:
        return _identity_str
    if _is_pydantic_schema(into):
        return _make_type_adapter(into).validate_json
    if _is_dataclass_type(into):
        return lambda raw: _decode_dataclass_json(into, raw)
    raise TypeError(
        "listen(into=...) requires str, a dataclass, a Pydantic model, "
        f"or a Union/Annotated schema, got {into!r}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class Notification[T = str]:
    pid: int
    channel: str
    payload: T
    reconnected: bool = False


class Listener[T = str]:
    """Async PostgreSQL `LISTEN` / `NOTIFY` subscriber on a dedicated direct connection."""

    __slots__ = ("_decode", "_rust")

    def __init__(
        self,
        rust_listener: RustListener,
        *,
        decoder: Callable[[str], T],
    ) -> None:
        self._rust = rust_listener
        self._decode = decoder

    async def recv(
        self,
        *,
        timeout: float | timedelta | None = None,  # noqa: ASYNC109 — forwarded to Rust Tokio recv wait
    ) -> Notification[T] | None:
        secs = normalize_timeout_seconds(timeout, "Listener.recv(timeout=...)", allow_zero=True)
        timeout_ms = None if secs is None else (0 if secs == 0 else max(1, round(secs * 1000)))
        raw = await self._rust.recv(timeout_ms=timeout_ms)
        if raw is None:
            return None
        pid, channel, payload, reconnected = raw
        return Notification(
            pid=pid,
            channel=channel,
            payload=self._decode(payload),
            reconnected=reconnected,
        )

    async def listen(self, channel: str | Channel[T]) -> None:
        name = channel.name if isinstance(channel, Channel) else validate_channel_name(channel)
        await self._rust.listen(name)

    async def unlisten(self, channel: str | Channel[T]) -> None:
        name = channel.name if isinstance(channel, Channel) else validate_channel_name(channel)
        await self._rust.unlisten(name)

    async def unlisten_all(self) -> None:
        await self._rust.unlisten_all()

    async def close(self) -> None:
        await self._rust.close()

    def __aiter__(self) -> AsyncIterator[Notification[T]]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[Notification[T]]:
        while True:
            note = await self.recv()
            if note is None:
                break
            yield note
