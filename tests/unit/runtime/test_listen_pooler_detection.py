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
