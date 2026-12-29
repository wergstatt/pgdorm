"""Typed async PostgreSQL LISTEN/NOTIFY listener context manager and iterator."""

import math
from collections.abc import Callable
from datetime import timedelta
from types import TracebackType
from typing import Self, cast

from pgdorm.runtime._primitives import (
    Channel,
    Notification,
    PoolEngine,
    RawListener,
    require_channel,
    resolve_listen,
)


def _timeout_to_ms(timeout: float | timedelta | None) -> int | None:
    if timeout is None:
        return None
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if secs <= 0.0:
        return 0
    return max(1, math.ceil(secs * 1000.0))


class Listener[T = str]:
    """Async context manager and async iterator for typed PostgreSQL notifications."""

    __slots__ = ("_decoders", "_raw")

    def __init__(self, raw: RawListener, *, decoders: dict[str, Callable[[str], T]]) -> None:
        self._raw = raw
        self._decoders = decoders

    async def listen(self, channel: Channel[T]) -> None:
        require_channel(channel, method="Listener.listen")
        await self._raw.listen(channel.name)
        self._decoders[channel.name] = channel.build_decoder()

    async def unlisten(self, channel: Channel[T]) -> None:
        require_channel(channel, method="Listener.unlisten")
        await self._raw.unlisten(channel.name)

    async def unlisten_all(self) -> None:
        await self._raw.unlisten_all()

    async def recv(
        self,
        *,
        timeout: float | timedelta | None = None,  # noqa: ASYNC109 — public API contract
    ) -> Notification[T] | None:
        raw_note = await self._raw.recv(timeout_ms=_timeout_to_ms(timeout))
        if raw_note is None:
            return None
        return Notification(
            pid=raw_note.pid,
            channel=raw_note.channel,
            payload=self._decoders[raw_note.channel](raw_note.payload),
            reconnected=raw_note.reconnected,
        )

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Notification[T]:
        note = await self.recv()
        if note is None:
            raise StopAsyncIteration
        return note

    async def close(self) -> None:
        await self._raw.close()


class _ListenContext[T = str]:
    """Async context manager opening and closing a dedicated Listener connection."""

    __slots__ = ("_auto_reconnect", "_channels", "_decoders", "_engine", "_listener")

    def __init__(
        self,
        engine: PoolEngine,
        channel: Channel[object],
        extra_channels: tuple[Channel[object], ...],
        *,
        auto_reconnect: bool = False,
    ) -> None:
        names, decoders = resolve_listen(channel, extra_channels)
        self._engine = engine
        self._channels = names
        # typing-boundary: resolve_listen per-channel decoders match _ListenContext[T] payload type
        self._decoders: dict[str, Callable[[str], T]] = cast(
            "dict[str, Callable[[str], T]]", decoders
        )
        self._auto_reconnect = auto_reconnect
        self._listener: Listener[T] | None = None

    async def __aenter__(self) -> Listener[T]:
        raw = await self._engine.open_listener(self._channels, auto_reconnect=self._auto_reconnect)
        self._listener = Listener(raw, decoders=dict(self._decoders))
        return self._listener

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._listener is not None:
            await self._listener.close()
            self._listener = None
