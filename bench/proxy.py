"""PostgreSQL v3 wire-observing TCP proxy on a dedicated thread for exact RTT & byte accounting."""

import asyncio
import contextlib
import threading
from dataclasses import dataclass

_SSL_OR_GSS_CODES = frozenset({80877103, 80877104})
_RTT_TAGS = frozenset({ord("S"), ord("Q")})  # Sync (extended query) and Simple Query
_PARSE_TAG = ord("P")
_QUERY_TAG = ord("Q")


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


class PgWireProxy:
    """Thread-hosted TCP proxy counting exact PG v3 Sync/Query RTTs, bytes, and SQL shapes.

    Running on its own daemon thread ensures synchronous ORMs (Django, Peewee) never block the
    proxy loop while waiting on socket reads.
    """

    def __init__(self, target_host: str, target_port: int) -> None:
        self._target_host = target_host
        self._target_port = target_port
        self._loop = asyncio.new_event_loop()
        self._thread: threading.Thread | None = None
        self._server: asyncio.Server | None = None
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._lock = threading.Lock()
        self.port: int = 0
        self._rtts = 0
        self._bytes_tx = 0
        self._bytes_rx = 0
        self._sql_statements: list[str] = []
        self._capture_sql = False

    def reset(self, *, capture_sql: bool = False) -> None:
        with self._lock:
            self._rtts = 0
            self._bytes_tx = 0
            self._bytes_rx = 0
            self._sql_statements.clear()
            self._capture_sql = capture_sql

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
                except BaseException as exc:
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

            t_c2s = asyncio.create_task(self._pipe_c2s(client_reader, pg_writer))
            t_s2c = asyncio.create_task(self._pipe_s2c(pg_reader, client_writer))
            self._active_tasks.update((t_c2s, t_s2c))
            try:
                _, pending = await asyncio.wait((t_c2s, t_s2c), return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            finally:
                self._active_tasks.discard(t_c2s)
                self._active_tasks.discard(t_s2c)
                for writer in (client_writer, pg_writer):
                    writer.close()
                    with contextlib.suppress(OSError):
                        await writer.wait_closed()
        finally:
            if me is not None:
                self._active_tasks.discard(me)

    async def _pipe_c2s(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        in_startup = True
        buf = bytearray()
        try:
            while chunk := await reader.read(65536):
                with self._lock:
                    self._bytes_tx += len(chunk)
                writer.write(chunk)
                await writer.drain()
                buf.extend(chunk)
                in_startup = self._parse_frontend_frames(buf, in_startup)
        except OSError, asyncio.CancelledError:
            pass

    def _parse_frontend_frames(self, buf: bytearray, in_startup: bool) -> bool:
        while True:
            if in_startup:
                if len(buf) < 8:
                    return True
                msg_len = int.from_bytes(buf[0:4], "big")
                if msg_len < 8 or len(buf) < msg_len:
                    return True
                code = int.from_bytes(buf[4:8], "big")
                del buf[:msg_len]
                if code not in _SSL_OR_GSS_CODES:
                    in_startup = False
                continue

            if len(buf) < 5:
                return False
            tag = buf[0]
            msg_len = int.from_bytes(buf[1:5], "big")
            frame_len = 1 + msg_len
            if len(buf) < frame_len:
                return False
            with self._lock:
                if tag in _RTT_TAGS:
                    self._rtts += 1
                if self._capture_sql:
                    payload = bytes(buf[5:frame_len])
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
            del buf[:frame_len]

    async def _pipe_s2c(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await reader.read(65536):
                with self._lock:
                    self._bytes_rx += len(chunk)
                writer.write(chunk)
                await writer.drain()
        except OSError, asyncio.CancelledError:
            pass
