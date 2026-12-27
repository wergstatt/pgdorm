"""Unit tests for async auth, wire protocol, streaming, listener, and pool-engine primitives."""

import asyncio
import base64
import hashlib
import importlib
import os
import struct
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode

pytestmark = pytest.mark.unit

_wire_mod = importlib.import_module("pgdorm.runtime._primitives._wire")
_wp_mod = importlib.import_module("pgdorm.runtime._primitives._wire_proto")
_wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")
_dsn_mod = importlib.import_module("pgdorm.runtime._primitives._dsn")
_eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")


def _pg_frame(tag: str, payload: bytes) -> bytes:
    return struct.pack("!BI", ord(tag), len(payload) + 4) + payload


def _error_frame(sqlstate: str, msg: str) -> bytes:
    body = b"SERROR\x00C" + sqlstate.encode() + b"\x00M" + msg.encode() + b"\x00\x00"
    return _pg_frame("E", body)


def _notify_frame(pid: int, channel: str, payload: str) -> bytes:
    body = struct.pack("!i", pid) + channel.encode() + b"\x00" + payload.encode() + b"\x00"
    return _pg_frame("A", body)


class _DummyTransport(asyncio.Transport):
    """Minimal in-process asyncio.Transport recording writes without mocks."""

    def __init__(
        self,
        *,
        closing: bool = False,
        close_raises: bool = False,
        extra: dict[str, object] | None = None,
    ) -> None:
        self.written = bytearray()
        self._closing = closing
        self._close_raises = close_raises
        self._extra = extra or {}

    def get_extra_info(self, name: str, default: object = None) -> object:
        return self._extra.get(name, default)

    def is_closing(self) -> bool:
        return self._closing

    def write(self, data: bytes | bytearray | memoryview) -> None:
        self.written.extend(data)

    def close(self) -> None:
        if self._close_raises:
            raise OSError("close failed")
        self._closing = True


class _FakeLoopNoneTls:
    async def start_tls(
        self,
        transport: object,
        protocol: object,
        sslcontext: object,
        *,
        server_hostname: str | None = None,
    ) -> None:
        return None


def _make_conn(
    *,
    closing: bool = False,
    host_entry: _dsn_mod.ParsedHost | None = None,
    backend_pid: int = 1234,
) -> tuple[_wire_mod.PgConnection, _wp_mod.PgWireProtocol, _DummyTransport]:
    proto = _wp_mod.PgWireProtocol()
    tr = _DummyTransport(closing=closing)
    proto.set_transport(tr)
    hs = _wt_mod.HandshakeResult(
        server_version="19.0",
        server_version_num=190_000,
        backend_pid=backend_pid,
        backend_secret=5678,
        tls_active=False,
        channel_binding=False,
        is_read_only=False,
    )
    conn = _wire_mod.PgConnection(proto, hs, host_entry=host_entry)
    return conn, proto, tr


class _StubPgConn(_wire_mod.PgConnection):
    """Lightweight PgConnection subclass for zero-mock listener, failover, and pool tests."""

    def __init__(
        self,
        *,
        closed: bool = False,
        fail_batch: bool = False,
        rows: list[_wt_mod.WireStmtResult] | None = None,
        host_label: str = "",
        on_close: Callable[[str], None] | None = None,
    ) -> None:
        proto = _wp_mod.PgWireProtocol()
        tr = _DummyTransport(closing=closed)
        proto.set_transport(tr)
        hs = _wt_mod.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=1234,
            backend_secret=5678,
            tls_active=False,
            channel_binding=False,
            is_read_only=False,
        )
        super().__init__(proto, hs)
        self.fail_batch = fail_batch
        self._stub_rows = rows
        self.host_label = host_label
        self._on_close = on_close
        self.recorded_sqls: list[str] = []

    def close(self) -> None:
        super().close()
        if self._on_close is not None:
            self._on_close(self.host_label)

    async def execute_batch(
        self,
        stmts: list[_wt_mod.WireStmt],
        *,
        on_flush: Callable[[_wire_mod.BatchFlushSummary], None] | None = None,
        stmt_offset: int = 0,
    ) -> list[_wt_mod.WireStmtResult]:
        if self.fail_batch:
            raise ConnectionError("batch failed")
        self.recorded_sqls.extend(s.sql for s in stmts)
        if self._stub_rows is not None:
            return self._stub_rows
        return []

    async def wait_notification(
        self, timeout_s: float | None = None
    ) -> _wt_mod.RawNotification | None:
        return None


def _one_row_result(raw: bytes, sql: str = "SELECT 'ok'") -> _wt_mod.WireStmtResult:
    col = _wt_mod.ColumnDesc(
        name="v", table_oid=0, attr_num=1, type_oid=25, type_size=-1, type_mod=-1, format_code=0
    )
    return _wt_mod.WireStmtResult(
        columns=(col,),
        raw_rows=[raw],
        rows_affected=1,
        command_tag="SELECT 1",
        prepared_hit=False,
        sql=sql,
        op_tag=None,
    )


# ---------------------------------------------------------------------------
# _auth.py edge cases
# ---------------------------------------------------------------------------


def test_auth_helpers_tls_oids_and_startup_packet() -> None:
    auth = importlib.import_module("pgdorm.runtime._primitives._auth")

    assert auth._parse_server_version_num("invalid.ver") == 0

    cert_512 = b"\x30\x01" + auth._SHA512_OIDS[0] + b"\xff"
    assert auth._tls_server_end_point(cert_512) == hashlib.sha512(cert_512).digest()

    cert_384 = b"\x30\x01" + auth._SHA384_OIDS[0] + b"\xff"
    assert auth._tls_server_end_point(cert_384) == hashlib.sha384(cert_384).digest()

    no_sock = _DummyTransport(extra={})
    auth._set_nodelay(no_sock)
    assert auth._extract_peer_cert(no_sock) is None

    parsed = _dsn_mod.parse_dsn("postgresql://u:p@127.0.0.1:5432/db?channel_binding=require")
    cfg = auth.HandshakeConfig(dsn=parsed, password="p", search_path_option="-c search_path=s")
    assert b"-c search_path=s" in auth._build_startup_packet(cfg)
    assert auth._parse_sasl_mechanisms(b"\x00\x00\x00\x0aSCRAM-SHA-256\x00") == ["SCRAM-SHA-256"]

    with pytest.raises(auth._AuthTransportError, match="channel_binding=require"):
        auth._choose_scram_mode(["SCRAM-SHA-256"], cfg)

    parsed_dis = _dsn_mod.parse_dsn("postgresql://u:p@127.0.0.1:5432/db?channel_binding=disable")
    cfg_dis = auth.HandshakeConfig(dsn=parsed_dis, password="p")
    with pytest.raises(auth._AuthTransportError, match="Unsupported SASL mechanisms"):
        auth._choose_scram_mode(["PLAIN"], cfg_dis)


def test_auth_async_tls_failure_and_sasl_handshake() -> None:
    auth = importlib.import_module("pgdorm.runtime._primitives._auth")
    parsed_direct = _dsn_mod.parse_dsn(
        "postgresql://u:p@127.0.0.1:1/db?sslmode=require&sslnegotiation=direct"
    )

    def _make_seq(msgs: list[tuple[int, bytes]]) -> Callable[[], Awaitable[tuple[int, bytes]]]:
        it = iter(msgs)

        async def _read() -> tuple[int, bytes]:
            return next(it)

        return _read

    async def _run() -> None:
        tr = _DummyTransport()
        with pytest.raises(auth._AuthTransportError, match="start_tls returned None"):
            await auth._upgrade_to_tls(
                _FakeLoopNoneTls(),  # ty: ignore[invalid-argument-type]
                tr,
                _wp_mod.PgWireProtocol(),
                parsed_direct,
                "127.0.0.1",
            )

        server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            host = _dsn_mod.ParsedHost(host="127.0.0.1", port=port)
            with pytest.raises(auth._AuthTransportError, match="TLS handshake failed"):
                await auth.open_pg_transport(
                    host,
                    parsed_direct,
                    _wp_mod.PgWireProtocol,
                    read_one_byte=lambda p: p.read_one_byte(),
                )
        finally:
            server.close()
            await server.wait_closed()

        sent: list[bytes] = []
        parsed_basic = _dsn_mod.parse_dsn("postgresql://alice:secret@127.0.0.1:5432/db")
        cfg_oauth = auth.HandshakeConfig(dsn=parsed_basic, password="", oauth_token="tok-123")
        unused_read = _make_seq([(ord("Z"), b"I")])
        assert (
            await auth._do_sasl_auth(["OAUTHBEARER"], cfg_oauth, sent.append, unused_read) is False
        )
        assert b"Bearer tok-123" in sent[-1]

        cfg_scram = auth.HandshakeConfig(dsn=parsed_basic, password="secret")
        with pytest.raises(auth._AuthPgError):
            await auth._do_sasl_auth(
                ["SCRAM-SHA-256"],
                cfg_scram,
                sent.append,
                _make_seq([(ord("E"), b"C28P01\x00Mbad auth\x00\x00")]),
            )
        with pytest.raises(auth._AuthTransportError, match="Expected SASLContinue"):
            await auth._do_sasl_auth(
                ["SCRAM-SHA-256"],
                cfg_scram,
                sent.append,
                _make_seq([(ord("R"), struct.pack("!I", 99))]),
            )

        salt_b64 = base64.b64encode(b"0123456789abcdef").decode("ascii")
        s_first = f"r=nonce123,s={salt_b64},i=4096".encode("ascii")
        with pytest.raises(auth._AuthTransportError, match="Expected SASLFinal"):
            await auth._do_sasl_auth(
                ["SCRAM-SHA-256"],
                cfg_scram,
                sent.append,
                _make_seq(
                    [(ord("R"), struct.pack("!I", 11) + s_first), (ord("R"), struct.pack("!I", 99))]
                ),
            )
        bad_v = b"v=" + base64.b64encode(b"\x00" * 32)
        with pytest.raises(auth._AuthTransportError, match="signature verification failed"):
            await auth._do_sasl_auth(
                ["SCRAM-SHA-256"],
                cfg_scram,
                sent.append,
                _make_seq(
                    [
                        (ord("R"), struct.pack("!I", 11) + s_first),
                        (ord("R"), struct.pack("!I", 12) + bad_v),
                    ]
                ),
            )
        ok_plus = await auth._do_sasl_auth(
            ["SCRAM-SHA-256"],
            cfg_scram,
            sent.append,
            _make_seq(
                [
                    (ord("R"), struct.pack("!I", 11) + s_first),
                    (ord("R"), struct.pack("!I", 12) + b"e=none"),
                ]
            ),
        )
        assert ok_plus is False

        await auth._handle_auth_request(struct.pack("!I", 3), cfg_scram, sent.append, unused_read)
        assert b"secret\x00" in sent[-1]
        await auth._handle_auth_request(
            struct.pack("!I", 5) + b"abcd", cfg_scram, sent.append, unused_read
        )
        assert b"md5" in sent[-1]
        with pytest.raises(auth._AuthTransportError, match="Unsupported PostgreSQL auth method"):
            await auth._handle_auth_request(
                struct.pack("!I", 99), cfg_scram, sent.append, unused_read
            )

        hs = await auth.run_startup_handshake(
            cfg_scram,
            sent.append,
            _make_seq(
                [
                    (ord("S"), b"malformed_no_nul"),
                    (ord("S"), b"server_version\x0019.0\x00"),
                    (ord("N"), b"Mnotice\x00\x00"),
                    (ord("Z"), b"I"),
                ]
            ),
        )
        assert hs.server_version == "19.0"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# _wire_proto.py, _wire.py, and _wire_stream.py edge cases
# ---------------------------------------------------------------------------


def test_wire_proto_framing_unix_cancel_and_notifications() -> None:
    desc = _wp_mod.pack_describe_stmt("s1")
    assert desc[0] == ord("D")
    assert desc[5:] == b"Ss1\x00"

    async def _run() -> None:
        received = bytearray()
        got_cancel = asyncio.Event()
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="pgd") as sock_dir:
            sock_path = Path(sock_dir) / ".s.PGSQL.5432"

            async def _on_unix(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                received.extend(await reader.readexactly(16))
                got_cancel.set()
                writer.close()
                await writer.wait_closed()

            server = await asyncio.start_unix_server(_on_unix, path=str(sock_path))
            try:
                await _wp_mod.send_cancel_request(sock_dir, 5432, 111, 222)
                await asyncio.wait_for(got_cancel.wait(), timeout=2.0)
            finally:
                server.close()
                await server.wait_closed()
        assert len(received) == 16

        proto = _wp_mod.PgWireProtocol()
        proto.connection_made(asyncio.BaseTransport())
        with pytest.raises(ConnectionError, match="transport is closed"):
            proto.send(b"x")

        proto.set_transport(_DummyTransport(close_raises=True, extra={}))
        proto.close()
        assert proto.is_closed is True
        with pytest.raises(ConnectionError, match="connection closed"):
            await proto._wait_more_data()

        proto2 = _wp_mod.PgWireProtocol()
        proto2.set_transport(_DummyTransport())
        proto2.data_received(_notify_frame(7, "ch", "hi")[:7])
        assert len(proto2.notifications) == 0
        assert await proto2.wait_notification(timeout_s=0) is None

        proto3 = _wp_mod.PgWireProtocol()
        proto3.set_transport(_DummyTransport())
        proto3._buf.extend(_notify_frame(8, "c1", "p1"))
        proto3._buf.extend(_notify_frame(9, "c2", "p2"))
        proto3._buf.extend(_pg_frame("Z", b"I"))
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        proto3._notify_waiter = waiter
        tag, payload = await proto3.read_message()
        assert tag == _wp_mod.TAG_READY_FOR_QUERY
        assert payload == b"I"
        assert waiter.done()
        assert len(proto3.notifications) == 2

    asyncio.run(_run())


def test_wire_connection_cancel_empty_batch_errors_and_drain() -> None:
    conn_no_host, _, _ = _make_conn(host_entry=None, backend_pid=0)
    conn_no_host._fire_cancel_request()

    conn_with_host, _, _ = _make_conn(
        host_entry=_dsn_mod.ParsedHost(host="127.0.0.1", port=5432),
        backend_pid=42,
    )
    conn_with_host._fire_cancel_request()

    async def _run() -> None:
        conn, _, _ = _make_conn()
        assert await conn.execute_batch([]) == []

        conn_closed, _, _ = _make_conn(closing=True)
        with pytest.raises(ConnectionError):
            await conn_closed.execute_batch([_wt_mod.WireStmt(sql="SELECT 1")])
        assert conn_closed.poisoned is True

        conn2, proto2, _ = _make_conn()
        proto2._buf.extend(_error_frame("42601", "first err"))
        proto2._buf.extend(_error_frame("42601", "second err"))
        proto2._buf.extend(_pg_frame("Z", b"I"))
        with pytest.raises(Exception, match="first err"):
            await conn2.execute_batch([_wt_mod.WireStmt(sql="BAD SQL")])

        conn3, proto3, _ = _make_conn()
        proto3._eof = True
        await conn3.drain_to_ready()
        assert conn3.poisoned is True

    asyncio.run(_run())


def test_wire_stream_errors_stale_cache_and_copy_in() -> None:
    ws = importlib.import_module("pgdorm.runtime._primitives._wire_stream")

    async def _run() -> None:
        # stream_query_batches: double error, trailing tag, 0A000 cache clear, on_flush=None
        conn, proto, _ = _make_conn()
        stmt = _wt_mod.WireStmt(sql="SELECT 1", cacheable=True)
        proto._buf.extend(_error_frame("0A000", "cached plan changed"))
        proto._buf.extend(_error_frame("42000", "second err"))
        proto._buf.extend(_pg_frame("C", b"SELECT 0\x00"))
        proto._buf.extend(_pg_frame("Z", b"I"))
        with pytest.raises(Exception, match="cached plan changed"):
            async for _ in ws.stream_query_batches(conn, stmt, batch_size=2, on_flush=None):
                pass
        assert len(conn._cache) == 0

        # execute_copy_in: error before COPY_IN_RESPONSE (preceded by Notice) + on_flush=None
        conn2, proto2, _ = _make_conn()
        proto2._buf.extend(_pg_frame("N", b"Mnotice\x00\x00"))
        proto2._buf.extend(_error_frame("42P01", "missing table"))
        proto2._buf.extend(_pg_frame("Z", b"I"))
        with pytest.raises(Exception, match="missing table"):
            await ws.execute_copy_in(conn2, "COPY x FROM STDIN", [b"a\n"], on_flush=None)

        # execute_copy_in: error + Notice after COPY_IN_RESPONSE (_finish_copy_in)
        conn2b, proto2b, _ = _make_conn()
        proto2b._buf.extend(_pg_frame("G", b"\x00\x00\x00"))
        proto2b._buf.extend(_pg_frame("N", b"Mnotice\x00\x00"))
        proto2b._buf.extend(_error_frame("22P02", "bad copy data"))
        proto2b._buf.extend(_pg_frame("Z", b"I"))
        with pytest.raises(Exception, match="bad copy data"):
            await ws.execute_copy_in(conn2b, "COPY x FROM STDIN", [b"bad\n"], on_flush=None)

        # execute_copy_in: closed transport -> BaseException sets poisoned
        conn3, _, _ = _make_conn(closing=True)
        with pytest.raises(ConnectionError):
            await ws.execute_copy_in(conn3, "COPY x FROM STDIN", [b"a\n"], on_flush=None)
        assert conn3.poisoned is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# _raw_listener.py, _engine_helpers.py, and _engine.py edge cases
# ---------------------------------------------------------------------------


def test_raw_listener_guardrails_errors_and_reconnect() -> None:
    rl = importlib.import_module("pgdorm.runtime._primitives._raw_listener")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")

    async def _run() -> None:
        ok_conn = _StubPgConn()
        fail_conn = _StubPgConn(fail_batch=True)

        async def _no_connect() -> _wire_mod.PgConnection:
            return ok_conn

        l_empty = rl.RawListener(ok_conn, [], connect_fn=_no_connect)
        await l_empty.subscribe_initial()
        assert ok_conn.recorded_sqls == []

        await l_empty.listen("ch1")
        await l_empty.listen("ch1")
        await l_empty.unlisten("not_subscribed")
        await l_empty.close()
        assert await l_empty.recv() is None

        await l_empty.listen("ch2")
        await l_empty.unlisten("ch1")
        await l_empty.unlisten_all()

        l_fail = rl.RawListener(fail_conn, ["ch1"], connect_fn=_no_connect)
        with pytest.raises(errs.WireTransportError):
            await l_fail.subscribe_initial()
        with pytest.raises(errs.WireTransportError):
            await l_fail.listen("ch2")
        with pytest.raises(errs.WireTransportError):
            await l_fail.unlisten("ch1")
        with pytest.raises(errs.WireTransportError):
            await l_fail.unlisten_all()

        l_closed = rl.RawListener(ok_conn, [], connect_fn=_no_connect, auto_reconnect=True)
        l_closed._closed = True
        assert await l_closed._reconnect() is False

        attempts = 0

        async def _flaky_connect() -> _wire_mod.PgConnection:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary")
            return _StubPgConn()

        l_re = rl.RawListener(
            _StubPgConn(closed=True), [], connect_fn=_flaky_connect, auto_reconnect=True
        )
        assert await l_re._reconnect() is True
        assert attempts == 2

        abort_holder: list[rl.RawListener] = []

        async def _aborting_connect() -> _wire_mod.PgConnection:
            abort_holder[0]._closed = True
            raise OSError("aborted")

        l_abort = rl.RawListener(
            _StubPgConn(closed=True), ["ch"], connect_fn=_aborting_connect, auto_reconnect=True
        )
        abort_holder.append(l_abort)
        assert await l_abort._reconnect() is False

        l_no_re = rl.RawListener(
            _StubPgConn(closed=True), ["ch"], connect_fn=_no_connect, auto_reconnect=False
        )
        assert await l_no_re.recv() is None

    asyncio.run(_run())


def test_engine_helpers_silent_wire_secrets_and_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eh = importlib.import_module("pgdorm.runtime._primitives._engine_helpers")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")

    w_empty = eh.compiled_to_silent_wire(SimpleNamespace(sql="SELECT 1"))
    assert w_empty.params == ()

    w_params = eh.compiled_to_silent_wire(
        SimpleNamespace(
            sql="SELECT $1, $2",
            params=(42, "hi"),
            param_oids=(23, 0),
            param_types=("int4", "text"),
        )
    )
    assert len(w_params.params) == 2
    assert w_params.param_oids[0] == 23
    assert w_params.param_oids[1] != 0

    silent_list = eh.make_silent_wire_stmts([_wt_mod.WireStmt(sql="SELECT 1", cacheable=True)])
    assert silent_list[0].silent is True
    assert silent_list[0].cacheable is False

    raw_row = struct.pack("!Hi", 1, 2) + b"ok"
    col = _wt_mod.ColumnDesc(
        name="v", table_oid=0, attr_num=1, type_oid=25, type_size=-1, type_mod=-1, format_code=0
    )
    assert eh.hydrate_silent_rows([raw_row], (col,)) == [("ok",)]
    assert eh.format_search_path(None) is None
    assert eh.format_search_path([]) is None

    async def _run() -> None:
        with pytest.raises(TypeError, match="password must be str or callable"):
            await eh.resolve_secret(123, None)
        with pytest.raises(TypeError, match="Credential provider must return str"):
            await eh.resolve_secret(lambda: 123, None)

        conn_ro = _StubPgConn(rows=[_one_row_result(b"off", "SHOW transaction_read_only")])
        assert await eh.check_session_attrs(conn_ro, "custom-unknown") is True

        # prefer-standby failover: host1 RW saved as fallback, host2 RO closes fallback
        closed_hosts: list[str] = []

        async def _fake_try(
            _dsn: _dsn_mod.ParsedDsn, host: _dsn_mod.ParsedHost, _opts: object
        ) -> tuple[_StubPgConn, None]:
            val = b"on" if host.host == "standby" else b"off"
            return (
                _StubPgConn(
                    rows=[_one_row_result(val, "SHOW transaction_read_only")],
                    host_label=host.host,
                    on_close=closed_hosts.append,
                ),
                None,
            )

        monkeypatch.setattr(eh, "_try_connect_host", _fake_try)
        parsed = _dsn_mod.parse_dsn(
            "postgresql://u:p@primary:5432,standby:5432/db?target_session_attrs=prefer-standby"
        )
        chosen = await eh.open_raw_connection(parsed, opts.PoolConfig(), prepared_statements=True)
        assert isinstance(chosen, _StubPgConn)
        assert chosen.host_label == "standby"
        assert closed_hosts == ["primary"]

    asyncio.run(_run())


class _TestPoolEngine(_eng_mod.PoolEngine):
    raw_conn_factory: Callable[[], _wire_mod.PgConnection] | None = None

    async def _open_raw_connection(self) -> _wire_mod.PgConnection:
        assert self.raw_conn_factory is not None
        return self.raw_conn_factory()


def test_pool_engine_lifecycle_guards_and_silent_exec() -> None:
    eh = importlib.import_module("pgdorm.runtime._primitives._engine_helpers")
    opts = importlib.import_module("pgdorm.runtime._primitives._options")
    errs = importlib.import_module("pgdorm.runtime._primitives._errors")
    parsed = _dsn_mod.parse_dsn("postgresql://u:p@127.0.0.1:5432/db")

    async def _run() -> None:
        engine = _TestPoolEngine(
            "postgresql://u:p@127.0.0.1:5432/db",
            parsed,
            max_size=2,
            search_path_sql='"app"',
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(test_before_acquire=True),
        )
        bucket = engine._get_loop_bucket()
        engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))

        fail_open = _StubPgConn(fail_batch=True)
        engine.raw_conn_factory = lambda: fail_open
        with pytest.raises(ConnectionError):
            await engine._open_connection()
        assert fail_open.is_closed is True

        with pytest.raises(ConnectionError):
            await engine.acquire()
        assert not bucket.sem.locked()

        bad_idle = _StubPgConn(fail_batch=True)
        good_conn = _StubPgConn(rows=[_one_row_result(struct.pack("!Hi", 1, 2) + b"ok")])
        engine._search_path_sql = None
        engine.raw_conn_factory = lambda: good_conn
        bucket.idle.append(bad_idle)
        acquired = await engine.acquire()
        assert acquired is good_conn
        assert bad_idle.is_closed is True
        engine.release(acquired)

        rows, affected = await engine.execute_compiled_silent(SimpleNamespace(sql="SELECT 'ok'"))
        assert rows == [("ok",)]
        assert affected == 1

        good_conn._stub_rows = []
        rows_empty, affected_empty = await engine.execute_compiled_silent(
            SimpleNamespace(sql="SELECT 1")
        )
        assert rows_empty == []
        assert affected_empty == 0

        good_conn.fail_batch = True
        with pytest.raises(errs.WireTransportError):
            await engine.execute_silent([_wt_mod.WireStmt(sql="SELECT 1")])

        with pytest.raises(errs.WireTransportError):
            await engine.open_listener(["ch1"])
        assert len(engine._listeners) == 0

        tx_engine = _eng_mod.PoolEngine(
            "postgresql://u:p@127.0.0.1:5432/db",
            parsed,
            max_size=1,
            search_path_sql=None,
            pool_mode=PoolMode.TRANSACTION,
            prepared_statements=True,
            config=opts.PoolConfig(),
        )
        with pytest.raises(RuntimeError, match="pool_mode='direct'"):
            await tx_engine.open_listener(["ch1"])

        tx_engine._created_pid = os.getpid() + 1
        with pytest.raises(pgd.PgdormError, match=r"os\.fork"):
            await tx_engine.acquire()
        tx_engine._created_pid = os.getpid()
        tx_engine._closed = True
        with pytest.raises(errs.WireTransportError, match="Pool is closed"):
            await tx_engine.acquire()

        # dsn, redacted_dsn, max_lifetime expiry, unknown release, temp cache, close w/ in_use
        assert engine.dsn == "postgresql://u:p@127.0.0.1:5432/db"
        assert "***" in engine.redacted_dsn
        life_engine = _TestPoolEngine(
            "postgresql://u:p@127.0.0.1:5432/db",
            parsed,
            max_size=2,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(max_lifetime=0.001),
        )
        expired_conn = _StubPgConn()
        assert life_engine._is_conn_expired(expired_conn, now=expired_conn.created_at + 10.0)
        life_engine.release(expired_conn)
        assert expired_conn.is_closed is True
        idle_engine = _TestPoolEngine(
            "postgresql://u:p@127.0.0.1:5432/db",
            parsed,
            max_size=2,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=True,
            config=opts.PoolConfig(max_lifetime=None, idle_timeout=0.001),
        )
        idle_conn = _StubPgConn()
        assert idle_engine._is_conn_expired(idle_conn, now=idle_conn.last_used_at + 10.0)

        # Active other bucket with in_use conn is kept; temp cache cleared; close() closes in_use
        other_loop = SimpleNamespace(is_closed=lambda: False, is_running=lambda: True)
        other_bucket = eh.LoopBucket(
            other_loop,  # ty: ignore[invalid-argument-type]
            2,
        )
        in_use_conn = _StubPgConn()
        in_use_conn.initialized_temps.add("tmp_t")
        other_bucket.in_use.add(in_use_conn)
        life_engine._buckets[999_999] = other_bucket
        life_engine._prune_stale_buckets_locked(id(asyncio.get_running_loop()))
        assert 999_999 in life_engine._buckets
        life_engine.clear_temp_table_cache({"tmp_t"})
        assert "tmp_t" not in in_use_conn.initialized_temps
        await life_engine.close()
        assert in_use_conn.is_closed is True
        life_engine.clear_temp_table_cache({"tmp_t"})

    asyncio.run(_run())
