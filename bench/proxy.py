"""PostgreSQL v3 wire TCP proxy on a dedicated thread for turnaround RTT & byte accounting."""

import asyncio
import contextlib
import socket
import threading
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse, urlunparse

_SSL_OR_GSS_CODES = frozenset({80877103, 80877104})
_PARSE_TAG = ord("P")
_QUERY_TAG = ord("Q")
_BACKEND_TURN_TAGS = frozenset({ord("Z"), ord("G")})  # ReadyForQuery and CopyInResponse


class _ConnTurnState:
    __slots__ = ("expect_request", "in_startup")

    def __init__(self) -> None:
        self.in_startup = True
        self.expect_request = True


@dataclass(frozen=True, kw_only=True, slots=True)
class WireStats:
    rtts: int
    bytes_tx: int
    bytes_rx: int
    sql_statements: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, int]:
        return {
            "rtts": self.rtts,
            "bytes_tx": self.bytes_tx,
            "bytes_rx": self.bytes_rx,
        }


def rewrite_dsn_for_proxy(dsn: str, proxy_port: int) -> str:
    parsed = urlparse(dsn)
    auth = ""
    if parsed.username:
        auth = parsed.username
        if parsed.password is not None:
            auth += f":{parsed.password}"
        auth += "@"
    return urlunparse(parsed._replace(netloc=f"{auth}127.0.0.1:{proxy_port}"))


def normalize_sql_shape(sql: str) -> str:
    return " ".join(sql.split())


class PgWireProxy:
    """Thread-hosted TCP proxy counting true network turnarounds, wire bytes, and SQL shapes.

    A turnaround (RTT) is counted whenever a client->server burst starts after server->client
    bytes have arrived (post-startup). This accurately captures multi-wait exchanges like
    COPY FROM STDIN (Query -> CopyInResponse -> CopyData/CopyDone -> ReadyForQuery = 2 RTTs)
    as well as pipelined multi-Sync bursts (1 RTT), regardless of driver message framing.
    """

    def __init__(
        self, target_host: str, target_port: int, *, one_way_delay_ms: float = 0.0
    ) -> None:
        self._target_host = target_host
        self._target_port = target_port
        self._one_way_delay_s = max(0.0, float(one_way_delay_ms) / 1000.0)
        self._loop = asyncio.new_event_loop()
        self._thread: threading.Thread | None = None
        self._server: asyncio.Server | None = None
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._conn_states: set[_ConnTurnState] = set()
        self._lock = threading.Lock()
        self.port: int = 0
        self._rtts = 0
        self._bytes_tx = 0
        self._bytes_rx = 0
        self._sql_statements: list[str] = []
        self._capture_sql = False

    def set_delay(self, one_way_delay_ms: float) -> None:
        with self._lock:
            self._one_way_delay_s = max(0.0, float(one_way_delay_ms) / 1000.0)

    def reset(self, *, capture_sql: bool = False) -> None:
        with self._lock:
            self._rtts = 0
            self._bytes_tx = 0
            self._bytes_rx = 0
            self._sql_statements.clear()
            self._capture_sql = capture_sql
            for st in self._conn_states:
                st.expect_request = True

    def snapshot(self) -> WireStats:
        with self._lock:
            return WireStats(
                rtts=self._rtts,
                bytes_tx=self._bytes_tx,
                bytes_rx=self._bytes_rx,
                sql_statements=tuple(self._sql_statements),
            )

    async def start(self) -> int:
        ready = threading.Event()
        err: list[BaseException] = []

        def _runner() -> None:
            asyncio.set_event_loop(self._loop)

            async def _serve() -> None:
                try:
                    self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
                    self.port = int(self._server.sockets[0].getsockname()[1])
                except BaseException as exc:  # noqa: BLE001 — forwarded to caller thread
                    err.append(exc)
                finally:
                    ready.set()

            self._loop.run_until_complete(_serve())
            if not err:
                self._loop.run_forever()
            self._loop.close()

        self._thread = threading.Thread(target=_runner, name="pg-wire-proxy", daemon=True)
        self._thread.start()
        ready.wait(timeout=5.0)
        if err:
            raise err[0]
        return self.port

    async def close(self) -> None:
        async def _shutdown() -> None:
            for task in list(self._active_tasks):
                task.cancel()
            if self._active_tasks:
                await asyncio.gather(*self._active_tasks, return_exceptions=True)
            if self._server is not None:
                self._server.close()
                self._server = None

        if self._thread is not None and self._thread.is_alive():
            fut = asyncio.run_coroutine_threadsafe(_shutdown(), self._loop)
            fut.result(timeout=5.0)
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5.0)
            self._thread = None

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        me = asyncio.current_task()
        if me is not None:
            self._active_tasks.add(me)
        try:
            try:
                pg_reader, pg_writer = await asyncio.open_connection(
                    self._target_host, self._target_port
                )
            except OSError:
                client_writer.close()
                return

            for w in (client_writer, pg_writer):
                sock = w.get_extra_info("socket")
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            state = _ConnTurnState()
            with self._lock:
                self._conn_states.add(state)
            q_c2s: asyncio.Queue[tuple[float, bytes] | None] = asyncio.Queue()
            q_s2c: asyncio.Queue[tuple[float, bytes] | None] = asyncio.Queue()
            t_c2s = asyncio.create_task(self._pipe_c2s(client_reader, pg_writer, state, q_c2s))
            t_s2c = asyncio.create_task(self._pipe_s2c(pg_reader, client_writer, state, q_s2c))
            t_w_c2s = asyncio.create_task(self._delayed_writer(q_c2s, pg_writer))
            t_w_s2c = asyncio.create_task(self._delayed_writer(q_s2c, client_writer))
            conn_tasks = (t_c2s, t_s2c, t_w_c2s, t_w_s2c)
            self._active_tasks.update(conn_tasks)
            try:
                _, pending = await asyncio.wait((t_c2s, t_s2c), return_when=asyncio.FIRST_COMPLETED)
                for task in (*pending, t_w_c2s, t_w_s2c):
                    task.cancel()
                await asyncio.gather(*conn_tasks, return_exceptions=True)
            finally:
                with self._lock:
                    self._conn_states.discard(state)
                for task in conn_tasks:
                    self._active_tasks.discard(task)
                for writer in (client_writer, pg_writer):
                    writer.close()
                    with contextlib.suppress(OSError):
                        await writer.wait_closed()
        finally:
            if me is not None:
                self._active_tasks.discard(me)

    async def _delayed_writer(
        self,
        queue: asyncio.Queue[tuple[float, bytes] | None],
        writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        try:
            while (item := await queue.get()) is not None:
                release_at, chunk = item
                rem = release_at - loop.time()
                if rem > 0.0:
                    await asyncio.sleep(rem)
                writer.write(chunk)
                await writer.drain()
        except OSError, asyncio.CancelledError:
            pass

    async def _pipe_c2s(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        state: _ConnTurnState,
        out_q: asyncio.Queue[tuple[float, bytes] | None],
    ) -> None:
        buf = bytearray()
        loop = asyncio.get_running_loop()
        try:
            while chunk := await reader.read(65536):
                with self._lock:
                    self._bytes_tx += len(chunk)
                    delay_s = self._one_way_delay_s
                    if not state.in_startup and state.expect_request:
                        self._rtts += 1
                        state.expect_request = False
                if delay_s > 0.0:
                    out_q.put_nowait((loop.time() + delay_s, chunk))
                else:
                    writer.write(chunk)
                    await writer.drain()
                buf.extend(chunk)
                self._parse_frontend_frames(buf, state)
        except OSError, asyncio.CancelledError:
            pass
        finally:
            out_q.put_nowait(None)

    def _capture_frontend_sql(self, tag: int, payload: bytes) -> None:
        if tag == _QUERY_TAG:
            sql = payload.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
            if sql:
                self._sql_statements.append(sql)
        elif tag == _PARSE_TAG:
            parts = payload.split(b"\x00", 2)
            if len(parts) >= 2:
                sql = parts[1].decode("utf-8", errors="replace").strip()
                if sql:
                    self._sql_statements.append(sql)

    def _consume_startup_frame(self, buf: bytearray, state: _ConnTurnState) -> bool:
        if len(buf) < 8:
            return False
        msg_len = int.from_bytes(buf[0:4], "big")
        if msg_len < 8 or len(buf) < msg_len:
            return False
        code = int.from_bytes(buf[4:8], "big")
        del buf[:msg_len]
        if code not in _SSL_OR_GSS_CODES:
            with self._lock:
                state.in_startup = False
                state.expect_request = True
        return True

    def _consume_regular_frame(self, buf: bytearray) -> bool:
        if len(buf) < 5:
            return False
        tag = buf[0]
        msg_len = int.from_bytes(buf[1:5], "big")
        frame_len = 1 + msg_len
        if len(buf) < frame_len:
            return False
        with self._lock:
            if self._capture_sql:
                self._capture_frontend_sql(tag, bytes(buf[5:frame_len]))
        del buf[:frame_len]
        return True

    def _parse_frontend_frames(self, buf: bytearray, state: _ConnTurnState) -> None:
        while (
            self._consume_startup_frame(buf, state)
            if state.in_startup
            else self._consume_regular_frame(buf)
        ):
            pass

    async def _pipe_s2c(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        state: _ConnTurnState,
        out_q: asyncio.Queue[tuple[float, bytes] | None],
    ) -> None:
        buf = bytearray()
        loop = asyncio.get_running_loop()
        try:
            while chunk := await reader.read(65536):
                with self._lock:
                    self._bytes_rx += len(chunk)
                    in_startup = state.in_startup
                    delay_s = self._one_way_delay_s
                if delay_s > 0.0:
                    out_q.put_nowait((loop.time() + delay_s, chunk))
                else:
                    writer.write(chunk)
                    await writer.drain()
                if in_startup:
                    continue
                buf.extend(chunk)
                self._parse_backend_frames(buf, state)
        except OSError, asyncio.CancelledError:
            pass
        finally:
            out_q.put_nowait(None)

    def _parse_backend_frames(self, buf: bytearray, state: _ConnTurnState) -> None:
        while len(buf) >= 5:
            tag = buf[0]
            msg_len = int.from_bytes(buf[1:5], "big")
            frame_len = 1 + msg_len
            if msg_len < 4 or len(buf) < frame_len:
                return
            if tag in _BACKEND_TURN_TAGS:
                with self._lock:
                    state.expect_request = True
            del buf[:frame_len]


_SHARED_PROXY: dict[str, tuple[PgWireProxy, str]] = {}


@contextlib.asynccontextmanager
async def shared_wire_proxy(dsn: str) -> AsyncGenerator[tuple[PgWireProxy, str]]:
    """Keep one `PgWireProxy` open for the lifetime of a worker process."""
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    port = await proxy.start()
    proxy_dsn = rewrite_dsn_for_proxy(dsn, port)
    _SHARED_PROXY[dsn] = (proxy, proxy_dsn)
    try:
        yield proxy, proxy_dsn
    finally:
        _SHARED_PROXY.pop(dsn, None)
        await proxy.close()


@contextlib.asynccontextmanager
async def open_wire_proxy(dsn: str) -> AsyncGenerator[tuple[PgWireProxy, str]]:
    """Reuse the worker-scoped shared `PgWireProxy`, or start a temporary one if none is active."""
    shared = _SHARED_PROXY.get(dsn)
    if shared is not None:
        yield shared
        return
    parsed = urlparse(dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    proxy_dsn = rewrite_dsn_for_proxy(dsn, await proxy.start())
    try:
        yield proxy, proxy_dsn
    finally:
        await proxy.close()


async def run_wire_audit(
    adapter: Any,
    dsn: str,
    schema: str,
    setup_fn: Callable[[Any], Any] | None,
    run_fn: Callable[[Any], Any],
    *,
    capture_sql: bool = False,
    warmup: int = 2,
) -> WireStats:
    """Route `adapter` through the shared wire proxy (or a temporary one) and measure 1 pass."""
    async with open_wire_proxy(dsn) as (proxy, proxy_dsn):
        await adapter.close()
        try:
            await adapter.connect(proxy_dsn, schema)
            for _ in range(warmup):
                if setup_fn is not None:
                    await setup_fn(adapter)
                await run_fn(adapter)
            if setup_fn is not None:
                await setup_fn(adapter)
            await asyncio.sleep(0.002)
            proxy.reset(capture_sql=capture_sql)
            await run_fn(adapter)
            await asyncio.sleep(0.002)
            return proxy.snapshot()
        finally:
            await adapter.close()
            await adapter.connect(dsn, schema)
