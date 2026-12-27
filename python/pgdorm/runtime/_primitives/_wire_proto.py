"""Low-level asyncio.Protocol transport framing for PostgreSQL v3 wire messages."""

import asyncio
import contextlib
import struct
from collections import deque

from pgdorm.runtime._primitives._wire_types import ColumnDesc, RawNotification

_U16 = struct.Struct("!H")
_I16 = struct.Struct("!h")
_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_HDR = struct.Struct("!BI")
_COL_META = struct.Struct("!IhIhih")

TAG_AUTH = ord("R")
TAG_BACKEND_KEY = ord("K")
TAG_BIND_COMPLETE = ord("2")
TAG_CLOSE_COMPLETE = ord("3")
TAG_COMMAND_COMPLETE = ord("C")
TAG_COPY_IN_RESPONSE = ord("G")
TAG_DATA_ROW = ord("D")
TAG_EMPTY_QUERY = ord("I")
TAG_ERROR = ord("E")
TAG_NO_DATA = ord("n")
TAG_NOTICE = ord("N")
TAG_NOTIFICATION = ord("A")
TAG_PARAM_DESC = ord("t")
TAG_PARAM_STATUS = ord("S")
TAG_PARSE_COMPLETE = ord("1")
TAG_PORTAL_SUSPENDED = ord("s")
TAG_READY_FOR_QUERY = ord("Z")
TAG_ROW_DESCRIPTION = ord("T")


def pack_frame(tag: int, payload: bytes | bytearray) -> bytes:
    return _HDR.pack(tag, len(payload) + 4) + bytes(payload)


def pack_parse(name: str, sql: str, param_oids: tuple[int, ...]) -> bytes:
    buf = bytearray()
    buf.extend(name.encode("utf-8"))
    buf.append(0)
    buf.extend(sql.encode("utf-8"))
    buf.append(0)
    buf.extend(_I16.pack(len(param_oids)))
    for oid in param_oids:
        buf.extend(_U32.pack(oid))
    return pack_frame(ord("P"), buf)


def pack_describe_stmt(name: str) -> bytes:
    return pack_frame(ord("D"), b"S" + name.encode("utf-8") + b"\x00")


def pack_describe_portal(name: str = "") -> bytes:
    return pack_frame(ord("D"), b"P" + name.encode("utf-8") + b"\x00")


def pack_close_stmt(name: str) -> bytes:
    return pack_frame(ord("C"), b"S" + name.encode("utf-8") + b"\x00")


def _pack_param_formats(buf: bytearray, param_formats: tuple[int, ...]) -> None:
    n_fmt = len(param_formats)
    if n_fmt == 0:
        buf.extend(_I16.pack(0))
        return
    first = param_formats[0]
    if all(f == first for f in param_formats):
        buf.extend(_I16.pack(1))
        buf.extend(_I16.pack(first))
        return
    buf.extend(_I16.pack(n_fmt))
    for fmt in param_formats:
        buf.extend(_I16.pack(fmt))


def _pack_result_formats(
    buf: bytearray, result_binary: bool, result_formats: tuple[int, ...] | None
) -> None:
    if result_formats:
        buf.extend(_I16.pack(len(result_formats)))
        for rf in result_formats:
            buf.extend(_I16.pack(rf))
        return
    buf.extend(_I16.pack(1))
    buf.extend(_I16.pack(1 if result_binary else 0))


def pack_bind(
    stmt_name: str,
    params: tuple[bytes | None, ...],
    param_formats: tuple[int, ...],
    *,
    result_binary: bool,
    result_formats: tuple[int, ...] | None = None,
) -> bytes:
    buf = bytearray()
    buf.append(0)  # unnamed portal
    buf.extend(stmt_name.encode("utf-8"))
    buf.append(0)
    _pack_param_formats(buf, param_formats)
    buf.extend(_I16.pack(len(params)))
    for p in params:
        if p is None:
            buf.extend(_I32.pack(-1))
        else:
            buf.extend(_I32.pack(len(p)))
            buf.extend(p)
    _pack_result_formats(buf, result_binary, result_formats)
    return pack_frame(ord("B"), buf)


def pack_execute(max_rows: int = 0) -> bytes:
    return pack_frame(ord("E"), b"\x00" + _I32.pack(max_rows))


SYNC_FRAME = b"S\x00\x00\x00\x04"
FLUSH_FRAME = b"H\x00\x00\x00\x04"
COPY_DONE_FRAME = b"c\x00\x00\x00\x04"
TERMINATE_FRAME = b"X\x00\x00\x00\x04"


def parse_row_description(payload: bytes) -> tuple[ColumnDesc, ...]:
    (ncols,) = _U16.unpack_from(payload, 0)
    pos = 2
    cols: list[ColumnDesc] = []
    for _ in range(ncols):
        nul = payload.index(0, pos)
        name = payload[pos:nul].decode("utf-8", errors="replace")
        pos = nul + 1
        table_oid, attr_num, type_oid, type_size, type_mod, fmt = _COL_META.unpack_from(
            payload, pos
        )
        pos += 18
        cols.append(
            ColumnDesc(
                name=name,
                table_oid=table_oid,
                attr_num=attr_num,
                type_oid=type_oid,
                type_size=type_size,
                type_mod=type_mod,
                format_code=fmt,
            )
        )
    return tuple(cols)


def parse_notification(payload: bytes) -> RawNotification:
    (pid,) = _I32.unpack_from(payload, 0)
    nul1 = payload.index(0, 4)
    channel = payload[4:nul1].decode("utf-8", errors="replace")
    nul2 = payload.index(0, nul1 + 1)
    body = payload[nul1 + 1 : nul2].decode("utf-8", errors="replace")
    return RawNotification(pid=pid, channel=channel, payload=body)


_CANCEL_REQUEST_CODE = 80877102


async def send_cancel_request(host: str, port: int, backend_pid: int, backend_secret: int) -> None:
    """Open an out-of-band PG v3 CancelRequest connection to abort a running backend query."""
    payload = struct.pack("!IIII", 16, _CANCEL_REQUEST_CODE, backend_pid, backend_secret)
    try:
        if host.startswith("/"):
            sock_path = f"{host.rstrip('/')}/.s.PGSQL.{port}"
            _, writer = await asyncio.wait_for(asyncio.open_unix_connection(sock_path), timeout=2.0)
        else:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=2.0)
        try:
            writer.write(payload)
            await asyncio.wait_for(writer.drain(), timeout=2.0)
        finally:
            writer.close()
    except BaseException:  # noqa: BLE001 — best-effort out-of-band cancel
        return


class PgWireProtocol(asyncio.Protocol):
    """Buffered asyncio.Protocol handling PG v3 message framing and async NOTIFY push."""

    __slots__ = (
        "_buf",
        "_data_waiter",
        "_eof",
        "_notify_waiter",
        "_transport",
        "bytes_recv",
        "bytes_sent",
        "closed_exc",
        "notifications",
        "tx_status",
    )

    def __init__(self) -> None:
        self._transport: asyncio.Transport | None = None
        self._buf = bytearray()
        self._data_waiter: asyncio.Future[None] | None = None
        self._notify_waiter: asyncio.Future[None] | None = None
        self._eof = False
        self.closed_exc: BaseException | None = None
        self.bytes_sent = 0
        self.bytes_recv = 0
        self.tx_status: bytes = b"I"
        self.notifications: deque[RawNotification] = deque()

    @property
    def is_closed(self) -> bool:
        return self._eof or self._transport is None or self._transport.is_closing()

    def set_transport(self, transport: asyncio.Transport) -> None:
        self._transport = transport

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if isinstance(transport, asyncio.Transport):
            self._transport = transport

    def data_received(self, data: bytes) -> None:
        self.bytes_recv += len(data)
        self._buf.extend(data)
        self._drain_idle_notifications()
        w = self._data_waiter
        if w is not None and not w.done():
            self._data_waiter = None
            w.set_result(None)

    def connection_lost(self, exc: Exception | None) -> None:
        self._eof = True
        self.closed_exc = exc
        err = exc or ConnectionError("PostgreSQL connection closed")
        dw, self._data_waiter = self._data_waiter, None
        nw, self._notify_waiter = self._notify_waiter, None
        for w in (dw, nw):
            if w is not None and not w.done():
                w.set_exception(err)

    def send(self, data: bytes | bytearray) -> None:
        if self._transport is None or self._transport.is_closing():
            raise ConnectionError("PostgreSQL transport is closed")
        self.bytes_sent += len(data)
        self._transport.write(data)

    def close(self) -> None:
        if self._transport is not None and not self._transport.is_closing():
            with contextlib.suppress(OSError, RuntimeError):
                self._transport.write(TERMINATE_FRAME)
            try:
                self._transport.close()
            except OSError, RuntimeError:
                sock = self._transport.get_extra_info("socket")
                raw = getattr(sock, "_sock", None)
                if raw is not None:
                    with contextlib.suppress(OSError):
                        raw.close()
        self._eof = True

    def _drain_idle_notifications(self) -> None:
        """If a listener is waiting for notifications while idle, extract 'A' frames."""
        if self._data_waiter is not None:
            return
        buf = self._buf
        off = 0
        n = len(buf)
        extracted = False
        while n - off >= 5:
            tag = buf[off]
            if tag != TAG_NOTIFICATION:
                break
            (mlen,) = _U32.unpack_from(buf, off + 1)
            end = off + 1 + mlen
            if end > n:
                break
            self.notifications.append(parse_notification(bytes(buf[off + 5 : end])))
            off = end
            extracted = True
        if off:
            del buf[:off]
        if extracted:
            nw = self._notify_waiter
            if nw is not None and not nw.done():
                self._notify_waiter = None
                nw.set_result(None)

    async def _wait_more_data(self) -> None:
        if self._eof:
            raise ConnectionError("PostgreSQL connection closed") from self.closed_exc
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._data_waiter = fut
        try:
            await fut
        finally:
            if self._data_waiter is fut:
                self._data_waiter = None

    async def read_one_byte(self) -> int:
        while not self._buf:
            await self._wait_more_data()
        val = self._buf[0]
        del self._buf[:1]
        return val

    def _try_pop_frame(self) -> tuple[int, bytes] | None:
        buf = self._buf
        if len(buf) < 5:
            return None
        tag = buf[0]
        (mlen,) = _U32.unpack_from(buf, 1)
        end = 1 + mlen
        if len(buf) < end:
            return None
        payload = bytes(buf[5:end])
        del buf[:end]
        return tag, payload

    def _push_notification(self, payload: bytes) -> None:
        self.notifications.append(parse_notification(payload))
        nw = self._notify_waiter
        if nw is not None and not nw.done():
            self._notify_waiter = None
            nw.set_result(None)

    def pop_frames_until_ready(self) -> list[tuple[int, bytes]]:
        """Pop all complete buffered frames up to and including ReadyForQuery."""
        buf = self._buf
        n = len(buf)
        off = 0
        out: list[tuple[int, bytes]] = []
        unpack_u32 = _U32.unpack_from
        while n - off >= 5:
            tag = buf[off]
            (mlen,) = unpack_u32(buf, off + 1)
            end = off + 1 + mlen
            if end > n:
                break
            payload = bytes(buf[off + 5 : end])
            off = end
            if tag == TAG_NOTIFICATION:
                self._push_notification(payload)
                continue
            out.append((tag, payload))
            if tag == TAG_READY_FOR_QUERY:
                if payload:
                    self.tx_status = payload[:1]
                break
        if off:
            del buf[:off]
        return out

    async def read_batch_frames(self) -> list[tuple[int, bytes]]:
        """Return 1..N complete frames (stopping at ReadyForQuery), awaiting socket if empty."""
        while True:
            frames = self.pop_frames_until_ready()
            if frames:
                return frames
            await self._wait_more_data()

    async def read_message(self) -> tuple[int, bytes]:
        while True:
            frame = self._try_pop_frame()
            if frame is None:
                await self._wait_more_data()
                continue
            tag, payload = frame
            if tag == TAG_NOTIFICATION:
                self._push_notification(payload)
                continue
            if tag == TAG_READY_FOR_QUERY and payload:
                self.tx_status = payload[:1]
            return tag, payload

    async def wait_notification(self, timeout_s: float | None = None) -> RawNotification | None:
        self._drain_idle_notifications()
        if self.notifications:
            return self.notifications.popleft()
        if timeout_s is not None and timeout_s <= 0:
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._notify_waiter = fut
        try:
            if timeout_s is None:
                await fut
            else:
                await asyncio.wait_for(fut, timeout=timeout_s)
        except TimeoutError:
            return None
        finally:
            if self._notify_waiter is fut:
                self._notify_waiter = None
        return self.notifications.popleft() if self.notifications else None
