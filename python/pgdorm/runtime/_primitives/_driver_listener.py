"""Dedicated PostgreSQL LISTEN connection over psycopg AsyncConnection.notifies()."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from functools import lru_cache

from pgdorm.model import func
from pgdorm.query import select_expr
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._primitives._driver_conn import PgConnection
from pgdorm.runtime._primitives._errors import WireTransportError, translate_wire_error
from pgdorm.runtime._primitives._listen import ListenGap
from pgdorm.runtime._primitives._wire_types import RawNotification, WireStmt, WireStmtResult


class _ListenPoolerModeError(RuntimeError):
    """Non-retryable RuntimeError raised when LISTEN detects a transaction pooler."""


@lru_cache(maxsize=1)
def backend_pid_wire_stmt() -> WireStmt:
    """Return the cached silent `SELECT pg_backend_pid()` wire statement."""
    compiled = compile_statement(select_expr(func("pg_backend_pid", returns=int)))
    return WireStmt(
        sql=compiled.sql,
        params=compiled.params,
        param_oids=compiled.param_oids,
        param_types=compiled.param_types,
        cacheable=False,
        silent=True,
    )


def extract_live_backend_pid(res: WireStmtResult) -> int | None:
    """Extract integer PID from a `backend_pid_wire_stmt()` result, or None if absent."""
    if not res.rows:
        return None
    row0 = res.rows[0]
    raw_pid = row0[0] if isinstance(row0, tuple) else row0
    return int(str(raw_pid)) if raw_pid is not None else None


def _check_direct_listen_pid(handshake_pid: int, res: WireStmtResult) -> None:
    live_pid = extract_live_backend_pid(res)
    if live_pid is not None and live_pid != handshake_pid:
        raise _ListenPoolerModeError(
            "LISTEN requires pool_mode='direct' "
            f"(detected transaction pooler: handshake pid={handshake_pid} != "
            f"live pg_backend_pid()={live_pid}); "
            "use pgd.DualPool(tx_dsn, direct_dsn) to route LISTEN onto a direct connection."
        )


async def _subscribe_and_verify_direct(conn: PgConnection, channels: list[str]) -> None:
    handshake_pid = conn.handshake.backend_pid
    check_pid = handshake_pid != 0
    stmts: list[WireStmt] = []
    if check_pid:
        stmts.append(backend_pid_wire_stmt())
    stmts.extend(
        WireStmt(sql=f"LISTEN {_quote_channel_ident(ch)}", cacheable=False) for ch in channels
    )
    if not stmts:
        return
    results = await conn.execute_batch(stmts)
    if check_pid and results:
        _check_direct_listen_pid(handshake_pid, results[0])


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
        "_pending_gap",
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
        self._pending_gap: ListenGap | None = None

    async def subscribe_initial(self) -> None:
        if self._conn is None or not self._channels:
            return
        try:
            await _subscribe_and_verify_direct(self._conn, self._channels)
        except _ListenPoolerModeError:
            raise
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
                await _subscribe_and_verify_direct(conn, self._channels)
            except _ListenPoolerModeError:
                if conn is not None:
                    with contextlib.suppress(OSError):
                        conn.close()
                self._closed = True
                raise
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
                self._pending_gap = ListenGap(channels=tuple(self._channels))
                return True
        return False

    async def _ensure_connected(self) -> PgConnection | None:
        conn = self._conn
        if conn is not None and not conn.is_closed:
            return conn
        if not self._auto_reconnect:
            if not self._closed:
                raise WireTransportError("PostgreSQL LISTEN connection closed")
            return None
        if not await self._reconnect():
            return None
        return self._conn

    def _tag_reconnected(self, note: RawNotification | None) -> RawNotification | None:
        if note is not None and self._mark_reconnected:
            self._mark_reconnected = False
            return RawNotification(
                pid=note.pid, channel=note.channel, payload=note.payload, reconnected=True
            )
        return note

    def _pop_pending_gap(self) -> ListenGap | None:
        gap = self._pending_gap
        self._pending_gap = None
        return gap

    def _on_disconnect(self, conn: PgConnection, exc: Exception | None) -> bool:
        """Close dropped connection; return True to retry reconnect, False to stop, or raise."""
        with contextlib.suppress(OSError):
            conn.close()
        self._conn = None
        if self._closed:
            return False
        if self._auto_reconnect:
            return True
        if exc is not None:
            raise translate_wire_error(exc) from exc
        raise WireTransportError("PostgreSQL LISTEN connection lost")

    async def _recv_once(
        self, timeout_s: float | None
    ) -> tuple[bool, RawNotification | ListenGap | None]:
        """Run one receive step; returns `(should_retry, item)`."""
        if (gap := self._pop_pending_gap()) is not None:
            return False, gap
        conn = await self._ensure_connected()
        if (gap := self._pop_pending_gap()) is not None:
            return False, gap
        if conn is None:
            return False, None
        try:
            note = await conn.wait_notification(timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 — handle psycopg OperationalError / socket close
            return self._on_disconnect(conn, exc), None
        if note is None and conn.is_closed:
            return self._on_disconnect(conn, None), None
        return False, self._tag_reconnected(note)

    async def recv(self, *, timeout_ms: int | None = None) -> RawNotification | ListenGap | None:
        timeout_s = None if timeout_ms is None else timeout_ms / 1000.0
        while not self._closed:
            retry, item = await self._recv_once(timeout_s)
            if not retry:
                return item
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
