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
    resolve_listen,
    validate_channel_name,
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

    __slots__ = ("_decoder", "_raw")

    def __init__(self, raw: RawListener, *, decoder: Callable[[str], T]) -> None:
        self._raw = raw
        self._decoder = decoder

    async def listen(self, channel: str | Channel[object]) -> None:
        ch_name = channel.name if isinstance(channel, Channel) else validate_channel_name(channel)
        await self._raw.listen(ch_name)

    async def unlisten(self, channel: str | Channel[object]) -> None:
        ch_name = channel.name if isinstance(channel, Channel) else validate_channel_name(channel)
        await self._raw.unlisten(ch_name)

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
            payload=self._decoder(raw_note.payload),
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

    __slots__ = ("_auto_reconnect", "_channels", "_decoder", "_engine", "_listener")

    def __init__(
        self,
        engine: PoolEngine,
        channel: str | Channel[object],
        extra_channels: tuple[str, ...],
        *,
        into: object = None,
        auto_reconnect: bool = False,
    ) -> None:
        names, decoder = resolve_listen(channel, extra_channels, into)
        self._engine = engine
        self._channels = names
        # typing-boundary: resolve_listen decoder matches _ListenContext[T] payload type
        self._decoder: Callable[[str], T] = cast("Callable[[str], T]", decoder)
        self._auto_reconnect = auto_reconnect
        self._listener: Listener[T] | None = None

    async def __aenter__(self) -> Listener[T]:
        raw = await self._engine.open_listener(self._channels, auto_reconnect=self._auto_reconnect)
        self._listener = Listener(raw, decoder=self._decoder)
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
