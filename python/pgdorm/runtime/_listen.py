from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Self

from pgdorm._pgdorm import RustListener


@dataclass(frozen=True, kw_only=True, slots=True)
class Notification:
    pid: int
    channel: str
    payload: str


class Listener:
    """Async PostgreSQL `LISTEN` / `NOTIFY` subscriber on a dedicated direct connection."""

    __slots__ = ("_rust",)

    def __init__(self, rust_listener: RustListener) -> None:
        self._rust = rust_listener

    async def recv(self, *, timeout: float | None = None) -> Notification | None:
        timeout_ms = None if timeout is None else max(0, int(timeout * 1000))
        raw = await self._rust.recv(timeout_ms=timeout_ms)
        if raw is None:
            return None
        pid, channel, payload = raw
        return Notification(pid=pid, channel=channel, payload=payload)

    async def listen(self, channel: str) -> None:
        await self._rust.listen(channel)

    async def unlisten(self, channel: str) -> None:
        await self._rust.unlisten(channel)

    async def close(self) -> None:
        await self._rust.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    def __aiter__(self) -> AsyncIterator[Notification]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[Notification]:
        while True:
            note = await self.recv()
            if note is None:
                break
            yield note
