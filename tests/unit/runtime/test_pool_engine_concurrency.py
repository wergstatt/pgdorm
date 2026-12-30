"""Unit tests for PoolEngine closed-pool races, double-close stats, and idle_timeout release."""

import asyncio
import importlib
from collections.abc import Callable
from typing import Any

import pytest

from pgdorm.enums import PoolMode

pytestmark = pytest.mark.unit

_dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
_eng = importlib.import_module("pgdorm.runtime._primitives._engine")
_errs = importlib.import_module("pgdorm.runtime._primitives._errors")
_opts = importlib.import_module("pgdorm.runtime._primitives._options")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")


class _StubPrepMgr:
    prepare_threshold: int | None = None
    prepared_max: int = 8
    last_hit: bool = False

    def __init__(self) -> None:
        self._names: dict[object, bytes] = {}
        self._counts: dict[object, int] = {}
        self._to_flush: list[bytes] = []

    def clear(self) -> bool:
        return False


class _StubPgHandle:
    transaction_status = 0

    def finish(self) -> None:
        return None


class _StubRaw:
    def __init__(self) -> None:
        self.closed = False
        self.broken = False
        self.pgconn = _StubPgHandle()
        self.adapters: object = None


class _DummyConn(_dc.PgConnection):
    def __init__(self) -> None:
        hs = _wt.HandshakeResult(
            server_version="19.0",
            server_version_num=190_000,
            backend_pid=1,
            tls_active=False,
            channel_binding=False,
        )
        super().__init__(_StubRaw(), hs, prep_mgr=_StubPrepMgr(), prepared_statements=False)

    async def execute_batch(
        self,
        stmts: list[Any],
        *,
        on_flush: object = None,
        stmt_offset: int = 0,
        report_stmt_index: bool = False,
        per_statement_timing: bool = False,
    ) -> list[Any]:
        _ = (stmts, on_flush, stmt_offset, report_stmt_index, per_statement_timing)
        return []


class _HookedEngine(_eng.PoolEngine):
    def __init__(
        self,
        factory: Callable[[], Any],
        *,
        max_size: int = 1,
        config: Any = None,
    ) -> None:
        super().__init__(
            "postgresql://u:p@127.0.0.1:5432/db",
            max_size=max_size,
            search_path_sql=None,
            pool_mode=PoolMode.DIRECT,
            prepared_statements=False,
            config=config or _opts.PoolConfig(),
        )
        self._factory = factory

    async def _open_raw_connection(self) -> Any:
        res = self._factory()
        if asyncio.iscoroutine(res):
            return await res
        return res


async def test_pool_engine_acquire_closed_during_wait_and_during_open() -> None:
    # 1. Pool closes while a waiter is blocked on bucket.sem.acquire().
    eng1 = _HookedEngine(_DummyConn, max_size=1)
    c1 = await eng1.acquire()
    waiter = asyncio.create_task(eng1.acquire())
    await asyncio.sleep(0)
    await eng1.close(grace=0)
    eng1.release(c1)
    with pytest.raises(_errs.WireTransportError, match="Pool is closed"):
        await waiter
    # Releasing c1 after eng1.close() already closed it must not double-count connections_closed.
    assert eng1.stats().connections_closed == 1

    # 2. Pool closes while _open_raw_connection() is in flight -> new conn closed & rejected.
    created: list[_DummyConn] = []

    async def _open_and_close() -> _DummyConn:
        conn = _DummyConn()
        created.append(conn)
        await eng2.close()
        return conn

    eng2 = _HookedEngine(_open_and_close, max_size=1)
    with pytest.raises(_errs.WireTransportError, match="Pool is closed"):
        await eng2.acquire()
    assert len(created) == 1
    assert created[0].is_closed is True
    assert eng2.stats().connections_closed == 1


async def test_pool_engine_release_does_not_evict_for_idle_timeout() -> None:
    eng = _HookedEngine(
        _DummyConn,
        max_size=1,
        config=_opts.PoolConfig(idle_timeout=0.01),
    )
    conn = await eng.acquire()
    # Simulate an active query/tx that ran longer than idle_timeout before returning to pool.
    conn._last_used_at -= 10.0
    eng.release(conn)
    assert conn.is_closed is False
    assert eng.stats().connections_idle == 1
    await eng.close()


async def test_pool_engine_concurrent_threads_acquire_and_close_no_deadlock_or_bucket_leak() -> (
    None
):
    import threading

    def _worker(
        eng: _HookedEngine, barrier: threading.Barrier, errors: list[BaseException]
    ) -> None:
        async def _run() -> None:
            barrier.wait(timeout=2.0)
            try:
                c = await eng.acquire()
            except _errs.WireTransportError:
                return
            eng.release(c)

        try:
            asyncio.run(_run())
        except BaseException as exc:  # noqa: BLE001 — surface thread failure
            errors.append(exc)

    def _closer(
        eng: _HookedEngine, barrier: threading.Barrier, errors: list[BaseException]
    ) -> None:
        async def _run() -> None:
            barrier.wait(timeout=2.0)
            await eng.close()

        try:
            asyncio.run(_run())
        except BaseException as exc:  # noqa: BLE001 — surface thread failure
            errors.append(exc)

    for _ in range(15):
        eng = _HookedEngine(_DummyConn, max_size=1, config=_opts.PoolConfig(acquire_timeout=2.0))
        barrier = threading.Barrier(3)
        errors: list[BaseException] = []
        threads = [
            threading.Thread(target=_worker, args=(eng, barrier, errors)),
            threading.Thread(target=_worker, args=(eng, barrier, errors)),
            threading.Thread(target=_closer, args=(eng, barrier, errors)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            assert not t.is_alive(), "interleaved acquire/close deadlocked"
        assert errors == []
        assert eng._buckets == {}
        assert eng._conn_bucket == {}

    # execute_silent preserves CancelledError with __cause__ is None (no self-chain).
    class _CancelConn(_DummyConn):
        async def execute_batch(
            self,
            stmts: list[Any],
            *,
            on_flush: object = None,
            stmt_offset: int = 0,
            report_stmt_index: bool = False,
            per_statement_timing: bool = False,
        ) -> list[Any]:
            _ = (stmts, on_flush, stmt_offset, report_stmt_index, per_statement_timing)
            raise asyncio.CancelledError

    eng_c = _HookedEngine(_CancelConn, max_size=1)
    with pytest.raises(asyncio.CancelledError) as cancel_info:
        await eng_c.execute_silent([_wt.WireStmt(sql="SELECT 1")])
    assert cancel_info.value.__cause__ is None
    await eng_c.close()


def test_socket_probe_all_liveness_branches() -> None:
    import socket

    sp = importlib.import_module("pgdorm.runtime._primitives._socket_probe")

    # Non-socket handle and negative fd return None poller and stay alive.
    assert sp.make_socket_poller(object()) is None
    assert sp.poll_socket_alive(None, object()) is True

    class _FakePg:
        def __init__(
            self, fd: int, *, status: int = 0, tx_status: int = 0, boom: bool = False
        ) -> None:
            self.socket = fd
            self.status = status
            self.transaction_status = tx_status
            self._boom = boom
            self.consumed = 0

        def consume_input(self) -> None:
            self.consumed += 1
            if self._boom:
                raise OSError("reset by peer")

    assert sp.make_socket_poller(_FakePg(-1)) is None

    s1, s2 = socket.socketpair()
    try:
        pg = _FakePg(s1.fileno())
        poller = sp.make_socket_poller(pg)
        assert poller is not None
        # 1. Idle quiet socket -> alive without calling consume_input.
        assert sp.poll_socket_alive(poller, pg) is True
        assert pg.consumed == 0

        # 2. POLLIN with healthy async message (e.g. notification): stays alive.
        s2.sendall(b"A")
        assert sp.poll_socket_alive(poller, pg) is True
        assert pg.consumed == 1

        # 3. POLLIN when pgconn does not satisfy protocol -> False.
        assert sp.poll_socket_alive(poller, object()) is False

        # 4. POLLIN when consume_input raises -> False.
        pg_boom = _FakePg(s1.fileno(), boom=True)
        assert sp.poll_socket_alive(poller, pg_boom) is False

        # 5. POLLIN when status != OK or tx_status != IDLE -> False.
        pg_bad = _FakePg(s1.fileno(), status=1)
        assert sp.poll_socket_alive(poller, pg_bad) is False
        pg_tx = _FakePg(s1.fileno(), status=0, tx_status=2)
        assert sp.poll_socket_alive(poller, pg_tx) is False

        # Drain the byte, then close peer -> EOF/POLLHUP evicts connection.
        s1.recv(1)
        s2.close()
        pg_eof = _FakePg(s1.fileno(), status=1)
        assert sp.poll_socket_alive(poller, pg_eof) is False
    finally:
        s1.close()
        s2.close()

    # Closed fd triggers POLLNVAL (_POLL_DEAD) -> False immediately.
    dead_pg = _FakePg(s1.fileno())
    assert sp.poll_socket_alive(poller, dead_pg) is False
