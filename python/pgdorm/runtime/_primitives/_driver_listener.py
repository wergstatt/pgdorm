"""Dedicated PostgreSQL LISTEN connection over psycopg AsyncConnection.notifies()."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from pgdorm.runtime._primitives._driver_conn import PgConnection
from pgdorm.runtime._primitives._errors import translate_wire_error
from pgdorm.runtime._primitives._wire_types import RawNotification, WireStmt


def _quote_channel_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class RawListener:
    """Manages a dedicated direct PG connection subscribed to LISTEN channels."""

    __slots__ = (
        "_auto_reconnect",
        "_channels",
        "_closed",
        "_conn",
        "_connect_fn",
        "_mark_reconnected",
        "_on_close",
    )

    def __init__(
        self,
        conn: PgConnection,
        channels: list[str],
        *,
        connect_fn: Callable[[], Awaitable[PgConnection]],
        auto_reconnect: bool = False,
        on_close: Callable[[RawListener], None] | None = None,
    ) -> None:
        self._conn: PgConnection | None = conn
        self._channels: list[str] = list(channels)
        self._connect_fn = connect_fn
        self._auto_reconnect = auto_reconnect
        self._on_close = on_close
        self._closed = False
        self._mark_reconnected = False

    async def subscribe_initial(self) -> None:
        if not self._channels or self._conn is None:
            return
        stmts = [
            WireStmt(sql=f"LISTEN {_quote_channel_ident(ch)}", cacheable=False)
            for ch in self._channels
        ]
        try:
            await self._conn.execute_batch(stmts)
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def listen(self, channel: str) -> None:
        if channel not in self._channels:
            self._channels.append(channel)
        if self._conn is None or self._closed:
            return
        try:
            await self._conn.execute_batch(
                [WireStmt(sql=f"LISTEN {_quote_channel_ident(channel)}", cacheable=False)]
            )
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def unlisten(self, channel: str) -> None:
        if channel in self._channels:
            self._channels.remove(channel)
        if self._conn is None or self._closed:
            return
        try:
            await self._conn.execute_batch(
                [WireStmt(sql=f"UNLISTEN {_quote_channel_ident(channel)}", cacheable=False)]
            )
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def unlisten_all(self) -> None:
        self._channels.clear()
        if self._conn is None or self._closed:
            return
        try:
            await self._conn.execute_batch([WireStmt(sql="UNLISTEN *", cacheable=False)])
        except BaseException as exc:
            raise translate_wire_error(exc) from exc

    async def _reconnect(self) -> bool:
        delay = 0.05
        while not self._closed:
            conn: PgConnection | None = None
            try:
                conn = await self._connect_fn()
                if self._channels:
                    stmts = [
                        WireStmt(sql=f"LISTEN {_quote_channel_ident(ch)}", cacheable=False)
                        for ch in self._channels
                    ]
                    await conn.execute_batch(stmts)
            except OSError, ConnectionError, RuntimeError, TimeoutError:
                if conn is not None:
                    with contextlib.suppress(OSError):
                        conn.close()
                if self._closed:
                    return False
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, 1.0)
            else:
                self._conn = conn
                self._mark_reconnected = True
                return True
        return False

    async def _ensure_connected(self) -> PgConnection | None:
        conn = self._conn
        if conn is not None and not conn.is_closed:
            return conn
        if not self._auto_reconnect or not await self._reconnect():
            return None
        return self._conn

    def _tag_reconnected(self, note: RawNotification | None) -> RawNotification | None:
        if note is not None and self._mark_reconnected:
            self._mark_reconnected = False
            return RawNotification(
                pid=note.pid, channel=note.channel, payload=note.payload, reconnected=True
            )
        return note

    async def recv(self, *, timeout_ms: int | None = None) -> RawNotification | None:
        timeout_s = None if timeout_ms is None else timeout_ms / 1000.0
        while not self._closed:
            conn = await self._ensure_connected()
            if conn is None:
                return None
            try:
                note = await conn.wait_notification(timeout_s=timeout_s)
            except Exception:  # noqa: BLE001 — handle psycopg OperationalError / socket close
                if self._closed or not self._auto_reconnect:
                    return None
                with contextlib.suppress(OSError):
                    conn.close()
                self._conn = None
                continue
            if note is None and conn.is_closed and self._auto_reconnect:
                self._conn = None
                continue
            return self._tag_reconnected(note)
        return None

    def force_close(self) -> None:
        self._closed = True
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    async def close(self) -> None:
        self.force_close()
        if self._on_close is not None:
            self._on_close(self)
