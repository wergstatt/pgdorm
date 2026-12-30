"""Unit tests for transaction-pooler detection in RawListener."""

import importlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.test_support.wire_stubs import FakeConn, empty_res

pytestmark = pytest.mark.unit


def _make_pid_conn(
    *, handshake_pid: int, live_pid: int, sent: list[list[str]]
) -> tuple[FakeConn, list[bool]]:
    closed_flag: list[bool] = []

    def _handler(stmts: list[object]) -> list[object]:
        sqls = [str(getattr(s, "sql", "")) for s in stmts]
        sent.append(sqls)
        out: list[object] = []
        for sql in sqls:
            if "pg_backend_pid" in sql:
                out.append(SimpleNamespace(rows=[(live_pid,)]))
            else:
                out.append(empty_res())
        return out

    conn = FakeConn(_handler)
    conn.handshake = replace(conn.handshake, backend_pid=handshake_pid)
    orig_close = conn.close

    def _track_close() -> None:
        closed_flag.append(True)
        orig_close()

    conn.close = _track_close
    return conn, closed_flag


async def test_listener_direct_backend_verifies_pid_in_single_1rtt_burst() -> None:
    mod = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
    sent: list[list[str]] = []
    conn, _ = _make_pid_conn(handshake_pid=4242, live_pid=4242, sent=sent)

    async def _connect() -> FakeConn:
        return conn

    listener = mod.RawListener(conn, ["jobs", "alerts"], connect_fn=_connect)
    await listener.subscribe_initial()

    assert len(sent) == 1
    assert any("pg_backend_pid" in s for s in sent[0])
    assert any('LISTEN "jobs"' in s for s in sent[0])
    assert any('LISTEN "alerts"' in s for s in sent[0])


async def test_listener_rejects_transaction_pooler_on_initial_and_reconnect() -> None:
    mod = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
    sent: list[list[str]] = []
    conn, _ = _make_pid_conn(handshake_pid=1001, live_pid=2002, sent=sent)

    async def _connect() -> FakeConn:
        return conn

    listener = mod.RawListener(conn, ["jobs"], connect_fn=_connect)
    with pytest.raises(RuntimeError, match=r"LISTEN requires pool_mode='direct'.*DualPool"):
        await listener.subscribe_initial()

    # Reconnect detecting a transaction pooler closes connection and raises instead of looping.
    sent_rc: list[list[str]] = []
    conn_ok, _ = _make_pid_conn(handshake_pid=3003, live_pid=3003, sent=sent_rc)
    conn_pooled, pooled_closed = _make_pid_conn(handshake_pid=3003, live_pid=9999, sent=sent_rc)

    async def _connect_pooled() -> FakeConn:
        return conn_pooled

    listener_rc = mod.RawListener(
        conn_ok, ["jobs"], connect_fn=_connect_pooled, auto_reconnect=True
    )
    await listener_rc.subscribe_initial()
    with pytest.raises(RuntimeError, match=r"LISTEN requires pool_mode='direct'.*DualPool"):
        await listener_rc._reconnect()
    assert pooled_closed


async def test_listener_and_doctor_edge_branches() -> None:
    import importlib
    from types import SimpleNamespace
    from typing import Any

    import pgdorm as pgd

    dl: Any = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
    doc: Any = importlib.import_module("pgdorm.runtime._pool._doctor")

    # extract_live_backend_pid on empty rows -> None
    assert dl.extract_live_backend_pid(SimpleNamespace(rows=())) is None

    # _subscribe_and_verify_direct with handshake_pid=0 and no channels returns early
    called = False

    class _ZeroConn:
        handshake = SimpleNamespace(backend_pid=0)

        async def execute_batch(self, _stmts: object) -> list[object]:
            nonlocal called
            called = True
            return []

    await dl._subscribe_and_verify_direct(_ZeroConn(), ())
    assert called is False

    # _ensure_connected: closed & auto_reconnect=False -> None; _reconnect() False -> None
    lst_closed = dl.RawListener(None, [], connect_fn=lambda: None, auto_reconnect=False)
    lst_closed._closed = True
    assert await lst_closed._ensure_connected() is None

    lst_rc_false = dl.RawListener(None, [], connect_fn=lambda: None, auto_reconnect=True)
    lst_rc_false._closed = True
    assert await lst_rc_false._ensure_connected() is None

    # _recv_once returns pending gap immediately, or (False, None) when conn is None
    lst_gap = dl.RawListener(None, [], connect_fn=lambda: None, auto_reconnect=False)
    lst_gap._closed = True
    lst_gap._pending_gap = dl.ListenGap(channels=("ch",))
    assert await lst_gap._recv_once(timeout_s=0.1) == (
        False,
        dl.ListenGap(channels=("ch",)),
    )
    assert await lst_gap._recv_once(timeout_s=0.1) == (False, None)

    # doctor check_pooler_mode skips when pg_backend_pid returns empty row
    class _EmptyPidConn:
        handshake = SimpleNamespace(backend_pid=1234)

        async def execute_batch(self, _stmts: object) -> list[object]:
            return [SimpleNamespace(rows=())]

    class _EmptyPidPool:
        class _Engine:
            async def acquire(self) -> _EmptyPidConn:
                return _EmptyPidConn()

            def release(self, _conn: object) -> None:
                return None

        _engine = _Engine()

    chk = await doc._probe_pooler_mode(_EmptyPidPool())
    assert chk.status == pgd.enums.CheckStatus.SKIP
