"""Unit tests for crash-recoverable drop_partition() and Listener disconnect/ListenGap."""

import importlib

import pytest

import pgdorm as pgd
from tests.test_support.dorm import DoorEvent

_ddl_ops = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
_dl = importlib.import_module("pgdorm.runtime._primitives._driver_listener")
_lst = importlib.import_module("pgdorm.runtime._pool._listener")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")


class _FakeListenConn:
    def __init__(
        self,
        events: list[object],
        *,
        closed_after_none: bool = False,
    ) -> None:
        self._events = list(events)
        self.is_closed = False
        self._closed_after_none = closed_after_none
        self.listened: list[str] = []
        self.handshake = _wt.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=123,
            tls_active=False,
            channel_binding=False,
        )

    async def execute_batch(self, stmts: list[object]) -> list[object]:
        out: list[object] = []
        for s in stmts:
            sql = getattr(s, "sql", "")
            self.listened.append(sql)
            rows: list[object] = [(123,)] if "pg_backend_pid" in sql else []
            out.append(
                _wt.WireStmtResult(
                    columns=(),
                    rows=rows,
                    rows_affected=len(rows),
                    command_tag="SELECT" if rows else "LISTEN",
                    prepared_hit=False,
                    sql=sql,
                    op_tag=None,
                )
            )
        return out

    async def wait_notification(self, *, timeout_s: float | None = None) -> object:
        _ = timeout_s
        if not self._events:
            if self._closed_after_none:
                self.is_closed = True
            return None
        ev = self._events.pop(0)
        if isinstance(ev, BaseException):
            self.is_closed = True
            raise ev
        return ev

    def close(self) -> None:
        self.is_closed = True


async def test_listener_without_reconnect_raises_on_disconnect_and_cleanly_ends_on_close() -> None:
    from typing import Any

    dl: Any = _dl
    conn = _FakeListenConn([OSError("connection terminated")])
    raw = dl.RawListener(conn, ["ch"], connect_fn=lambda: None, auto_reconnect=False)
    listener = _lst.Listener(raw, decoders={"ch": lambda s: s})

    with pytest.raises(pgd.runtime.WireTransportError):
        await listener.recv(timeout=1.0)

    # EOF (None with is_closed=True) also raises rather than looking like a timeout
    conn2 = _FakeListenConn([], closed_after_none=True)
    raw2 = dl.RawListener(conn2, ["ch"], connect_fn=lambda: None, auto_reconnect=False)
    listener2 = _lst.Listener(raw2, decoders={"ch": lambda s: s})
    with pytest.raises(pgd.runtime.WireTransportError, match="connection lost"):
        async for _ in listener2:
            pass

    # Genuine timeout (not closed) returns None; explicit close() ends async for cleanly
    conn3 = _FakeListenConn([], closed_after_none=False)
    raw3 = dl.RawListener(conn3, ["ch"], connect_fn=lambda: None, auto_reconnect=False)
    listener3 = _lst.Listener(raw3, decoders={"ch": lambda s: s})
    assert await listener3.recv(timeout=0.05) is None
    await listener3.close()
    items = [item async for item in listener3]
    assert items == []


async def test_listener_auto_reconnect_emits_listen_gap_immediately_before_messages() -> None:
    from typing import Any

    dl: Any = _dl
    c1 = _FakeListenConn([OSError("server restarted")])
    c2 = _FakeListenConn(
        [_wt.RawNotification(pid=99, channel="board", payload="after")],
        closed_after_none=False,
    )

    async def _reconnect() -> _FakeListenConn:
        return c2

    raw = dl.RawListener(c1, ["board"], connect_fn=_reconnect, auto_reconnect=True)
    listener = _lst.Listener(raw, decoders={"board": lambda s: s})

    first = await listener.recv(timeout=1.0)
    assert first == pgd.ListenGap(channels=("board",))
    assert any('LISTEN "board"' in s for s in c2.listened)

    second = await listener.recv(timeout=1.0)
    assert isinstance(second, pgd.runtime.Notification)
    assert second.payload == "after"
    assert second.reconnected is True


class _FakeDdlEngine:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows
        self.executed: list[str] = []

    async def acquire(self) -> object:
        engine = self

        class _Conn:
            async def execute_batch(self, stmts: list[object], **_kw: object) -> list[object]:
                out = []
                for s in stmts:
                    sql = getattr(s, "sql", "")
                    engine.executed.append(sql)
                    if "obj_description" in sql:
                        out.append(
                            _wt.WireStmtResult(
                                columns=(),
                                rows=list(engine._rows),
                                rows_affected=len(engine._rows),
                                command_tag="SELECT",
                                prepared_hit=False,
                                sql=sql,
                                op_tag=None,
                            )
                        )
                    else:
                        out.append(
                            _wt.WireStmtResult(
                                columns=(),
                                rows=[],
                                rows_affected=0,
                                command_tag="OK",
                                prepared_hit=False,
                                sql=sql,
                                op_tag=None,
                            )
                        )
                return out

        return _Conn()

    def release(self, _conn: object) -> None:
        pass

    @property
    def pool_mode(self) -> pgd.enums.PoolMode:
        return pgd.enums.PoolMode.SESSION

    @property
    def search_path_sql(self) -> str | None:
        return None

    def record_flush(self, _summary: object) -> None:
        pass


async def test_drop_partition_ownership_verification_and_crash_recovery() -> None:
    from typing import Any

    ddl_ops: Any = _ddl_ops
    # Unrelated standalone table without marker is refused
    eng_bad = _FakeDdlEngine([(False, None, None, None)])
    with pytest.raises(pgd.errors.SchemaLintError, match="Refusing to drop"):
        await ddl_ops.execute_drop_partition(eng_bad, DoorEvent, "not_a_part")

    # Missing partition raises unless if_exists=True
    eng_missing = _FakeDdlEngine([])
    with pytest.raises(pgd.errors.SchemaLintError, match="does not exist"):
        await ddl_ops.execute_drop_partition(eng_missing, DoorEvent, "door_event_2026_01")
    sql_noop = await ddl_ops.execute_drop_partition(
        eng_missing, DoorEvent, "door_event_2026_01", if_exists=True
    )
    assert "DROP TABLE IF EXISTS" in sql_noop

    # Interrupted drop (already detached with pgdorm marker) skips DETACH and runs DROP TABLE
    marker = ddl_ops._drop_part_marker("security", "door_event")
    eng_detached = _FakeDdlEngine([(False, None, None, marker)])
    sql_rec = await ddl_ops.execute_drop_partition(
        eng_detached, DoorEvent, "door_event_2026_01", concurrently=True
    )
    assert "DROP TABLE IF EXISTS" in sql_rec
    assert not any("DETACH PARTITION" in s for s in eng_detached.executed)
    assert any("DROP TABLE IF EXISTS" in s for s in eng_detached.executed)

    # Attached partition stamps comment, detaches, and drops
    eng_attached = _FakeDdlEngine([(True, "security", "door_event", None)])
    await ddl_ops.execute_drop_partition(
        eng_attached, DoorEvent, "door_event_2026_01", concurrently=True
    )
    assert any("COMMENT ON TABLE" in s and marker in s for s in eng_attached.executed)
    assert any("DETACH PARTITION" in s and "CONCURRENTLY" in s for s in eng_attached.executed)
    assert any("DROP TABLE IF EXISTS" in s for s in eng_attached.executed)
