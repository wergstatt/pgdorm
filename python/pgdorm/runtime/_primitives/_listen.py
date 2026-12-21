import inspect
import json
import types
import typing
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import Field, dataclass, is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Protocol, overload
from uuid import UUID

lazy from pydantic import TypeAdapter

from pgdorm._pgdorm import RustListener
from pgdorm.model import dump_json
from pgdorm.runtime._primitives._timeout import normalize_timeout_seconds

_PG_NOTIFY_MAX_BYTES = 8000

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
    byte_len = len(encoded.encode("utf-8"))
    if byte_len > _PG_NOTIFY_MAX_BYTES:
        raise ValueError(
            f"NOTIFY payload exceeds PostgreSQL's {_PG_NOTIFY_MAX_BYTES}-byte UTF-8 limit "
            f"({byte_len} bytes)."
        )
    return encoded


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


def _identity_str(raw: str) -> str:
    return raw


@overload
def build_payload_decoder(into: None) -> Callable[[str], str]: ...


@overload
def build_payload_decoder[T](into: type[T]) -> Callable[[str], T]: ...


def build_payload_decoder[T](into: type[T] | None) -> Callable[[str], T] | Callable[[str], str]:
    """Build a lazy decoder turning raw PostgreSQL `NOTIFY` text payloads into `T`."""
    if into is None or into is str:
        return _identity_str
    if _is_pydantic_model(into):
        return TypeAdapter(into).validate_json
    if isinstance(into, type) and isinstance(getattr(into, "__dataclass_fields__", None), Mapping):
        return lambda raw: _decode_dataclass_json(into, raw)
    raise TypeError(
        f"listen(into=...) requires str, a dataclass, or a Pydantic model, got {into!r}"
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

    async def listen(self, channel: str) -> None:
        await self._rust.listen(channel)

    async def unlisten(self, channel: str) -> None:
        await self._rust.unlisten(channel)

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
