"""Unit tests for cancellation propagation during cleanup, COMMIT shielding, and pool close."""

import asyncio
import importlib
from collections.abc import Callable, Sequence
from typing import Any, Self

import pytest

from pgdorm.enums import PoolMode
from tests.test_support.wire_stubs import FakeConn, FakeEngine

pytestmark = pytest.mark.unit

_cw = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_ds = importlib.import_module("pgdorm.runtime._primitives._driver_stream")
_opts = importlib.import_module("pgdorm.runtime._primitives._options")
_sp = importlib.import_module("pgdorm.runtime._exec._savepoint")
_tx = importlib.import_module("pgdorm.runtime._exec._tx")
_wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")


def _cancel_conn(tx_status: bytes = b"T") -> FakeConn:
    def _cancel(_stmts: list[object]) -> list[object]:
        raise asyncio.CancelledError

    return FakeConn(_cancel, tx_status=tx_status)


def _single_conn_engine(conn: FakeConn) -> FakeEngine:
    return FakeEngine(lambda: conn)


async def test_cancellation_during_cleanup_always_propagates_and_poisons() -> None:
    """CancelledError during rollback, savepoint unwind, ping, or stream cleanup never drops."""

    class _CancelStream:
        def __aiter__(self) -> Self:
            return self

        async def __anext__(self) -> object:
            raise StopAsyncIteration

        async def aclose(self) -> None:
            raise asyncio.CancelledError

    # 1. cleanup_conn_batch propagates CancelledError and poisons conn.
    c1 = _cancel_conn(b"T")
    with pytest.raises(asyncio.CancelledError):
        await _cw.cleanup_conn_batch(c1, [_cw.ROLLBACK_SILENT_WIRE_STMT])
    assert c1.poisoned is True

    # 2. _TxContext.__aexit__ propagates CancelledError during stream drain and ROLLBACK.
    c2 = _cancel_conn(b"T")

    async def _run_cancel_drain() -> None:
        async with _tx._TxContext(
            _single_conn_engine(c2),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=_opts.TxOptions(),
            tx_cls=_tx.Transaction,
        ) as tx2:
            tx2._active_stream = _CancelStream()
            raise LookupError("unwinding")

    with pytest.raises(asyncio.CancelledError):
        await _run_cancel_drain()
    assert c2.poisoned is True

    c3 = _cancel_conn(b"T")

    async def _run_cancel_rollback() -> None:
        async with _tx._TxContext(
            _single_conn_engine(c3),
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=_opts.TxOptions(),
            tx_cls=_tx.Transaction,
        ):
            raise LookupError("unwinding")

    with pytest.raises(asyncio.CancelledError):
        await _run_cancel_rollback()
    assert c3.poisoned is True

    # 3. Savepoint.__aexit__ propagates CancelledError during stream drain and ROLLBACK TO.
    c4 = _cancel_conn(b"T")
    tx4 = _tx.Transaction(_single_conn_engine(c4), c4)
    tx4._active_stream = _CancelStream()
    with pytest.raises(asyncio.CancelledError):
        await _sp.Savepoint(tx4, "sp_1").__aexit__(LookupError, LookupError("x"), None)
    assert c4.poisoned is True

    c5 = _cancel_conn(b"T")
    tx5 = _tx.Transaction(_single_conn_engine(c5), c5)
    with pytest.raises(asyncio.CancelledError):
        await _sp.Savepoint(tx5, "sp_1").__aexit__(LookupError, LookupError("x"), None)
    assert c5.poisoned is True
    assert tx5._aborted is True

    # 4. PoolEngine._ping_conn propagates CancelledError and closes the connection.
    eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")
    c6 = _cancel_conn(b"I")
    eng6 = eng_mod.PoolEngine(
        "postgresql://u@localhost/db",
        max_size=1,
        search_path_sql=None,
        pool_mode=PoolMode.DIRECT,
        prepared_statements=False,
        config=_opts.PoolConfig(),
    )
    with pytest.raises(asyncio.CancelledError):
        await eng6._ping_conn(c6)
    assert c6.is_closed is True

    # 5. _cleanup_early_stream_exit propagates CancelledError and poisons conn.
    c7 = _cancel_conn(b"T")
    with pytest.raises(asyncio.CancelledError):
        await _ds._cleanup_early_stream_exit(
            c7, [_wt.WireStmt(sql="SELECT 1", silent=True)], keep_conn_alive=True
        )
    assert c7.poisoned is True


async def test_shielded_commit_task_grace_second_cancel_and_notes() -> None:
    """Shielded COMMIT finishes within grace, ignores 2nd cancel early-return, and adds notes."""
    hlp = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
    txs = importlib.import_module("pgdorm.runtime._exec._tx_settings")

    # 1. Cancelled during COMMIT, finishes within grace -> note says committed, callbacks ran,
    #    and a second cancellation while waiting does not release the connection early.
    commit_gate = asyncio.Event()
    commit_started = asyncio.Event()
    events: list[str] = []

    class _SlowCommitConn(FakeConn):
        async def execute_batch(
            self,
            stmts: Sequence[Any],
            *,
            on_flush: Callable[[Any], None] | None = None,
            stmt_offset: int = 0,
            report_stmt_index: bool = False,
            per_statement_timing: bool = False,
        ) -> list[Any]:
            _ = (on_flush, stmt_offset, report_stmt_index, per_statement_timing)
            commit_started.set()
            await commit_gate.wait()
            events.append("committed_on_wire")
            return await super().execute_batch(stmts)

    conn1 = _SlowCommitConn(tx_status=b"T")
    eng1 = _single_conn_engine(conn1)

    async def _run_tx() -> None:
        async with _tx._TxContext(
            eng1,
            search_path=None,
            pool_mode=PoolMode.DIRECT,
            options=_opts.TxOptions(),
            tx_cls=_tx.Transaction,
        ) as tx:
            tx.on_commit(lambda: events.append("cb1"))
            tx.on_commit(lambda: events.append("cb2"))

    t = asyncio.create_task(_run_tx())
    await commit_started.wait()
    t.cancel()
    await asyncio.sleep(0.01)
    # Second cancellation while COMMIT is still in-flight must NOT release conn1 yet.
    t.cancel()
    await asyncio.sleep(0.01)
    assert eng1.released == []
    commit_gate.set()
    with pytest.raises(asyncio.CancelledError) as exc_info:
        await t
    assert events == ["committed_on_wire", "cb1", "cb2"]
    assert "the transaction was committed" in (exc_info.value.__notes__ or [])
    assert eng1.released == [conn1]

    # 2. Grace expiry while COMMIT is still stuck -> task is cancelled, note says outcome unknown.
    stuck_started = asyncio.Event()

    async def _stuck_commit() -> None:
        stuck_started.set()
        await asyncio.sleep(10.0)

    outcome = ["unknown"]
    stuck_task = asyncio.get_running_loop().create_task(_stuck_commit(), eager_start=True)
    await stuck_started.wait()

    async def _wait_stuck() -> None:
        await hlp.await_shielded_commit_task(stuck_task, outcome, grace=0.04)

    outer = asyncio.create_task(_wait_stuck())
    await asyncio.sleep(0.01)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError) as unknown_info:
        await outer
    assert stuck_task.done()
    assert "COMMIT outcome is unknown" in (unknown_info.value.__notes__ or [])

    # 3. Direct CancelledError raised by callback 1 (without task cancel) still runs callback 2.
    ran: list[str] = []

    def _raise_cancel() -> None:
        ran.append("cb1")
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await hlp.run_on_commit_callbacks([_raise_cancel, lambda: ran.append("cb2")])
    assert ran == ["cb1", "cb2"]

    # 4. Empty pipeline(commit=True) with on_commit callbacks still executes callbacks cleanly.
    cb_empty: list[str] = []
    c_empty = FakeConn(tx_status=b"I")
    tx_empty = _tx.Transaction(_single_conn_engine(c_empty), c_empty)
    tx_empty.on_commit(lambda: cb_empty.append("empty_pipe"))
    async with tx_empty.pipeline(commit=True):
        pass
    assert cb_empty == ["empty_pipe"]
    _ = txs


async def test_pool_engine_close_grace_event_timeout_and_cancel() -> None:
    """PoolEngine.close(grace=...) validates grace, drains via Event, and handles expiry/cancel."""
    eng_mod = importlib.import_module("pgdorm.runtime._primitives._engine")
    dual_mod = importlib.import_module("pgdorm.runtime._pool._dual")
    pool_mod = importlib.import_module("pgdorm.runtime._pool._pool")

    class _MemEngine(eng_mod.PoolEngine):
        def __init__(self) -> None:
            super().__init__(
                "postgresql://u@localhost/db",
                max_size=2,
                search_path_sql=None,
                pool_mode=PoolMode.DIRECT,
                prepared_statements=False,
                config=_opts.PoolConfig(),
            )

        async def _open_raw_connection(self) -> FakeConn:
            return FakeConn()

    # 1. Invalid grace values fail loudly.
    eng_bad = _MemEngine()
    with pytest.raises(ValueError, match="grace"):
        await eng_bad.close(grace=-1.0)
    with pytest.raises(TypeError, match="grace"):
        await eng_bad.close(grace="bad")  # ty: ignore[invalid-argument-type]
    await eng_bad.close(grace=0)

    # 2. Grace waits until release() wakes the Event immediately.
    eng_ok = _MemEngine()
    c1 = await eng_ok.acquire()
    close_task = asyncio.create_task(eng_ok.close(grace=5.0))
    await asyncio.sleep(0.01)
    assert not close_task.done()
    assert c1.is_closed is False
    eng_ok.release(c1)
    await asyncio.wait_for(close_task, timeout=1.0)
    assert c1.is_closed is True

    # 3. Cancelling close() mid-grace immediately force-closes remaining connections.
    eng_can = _MemEngine()
    c2 = await eng_can.acquire()
    can_task = asyncio.create_task(eng_can.close(grace=5.0))
    await asyncio.sleep(0.01)
    can_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await can_task
    assert c2.is_closed is True

    # 4. DualPool.close() cancels both inner closes and force-closes on cancellation.
    eng_tx, eng_dir = _MemEngine(), _MemEngine()
    ctx_conn = await eng_tx.acquire()
    dir_conn = await eng_dir.acquire()
    tx_p = pool_mod.Pool._from_engine(eng_tx, search_path=None, pool_mode=PoolMode.TRANSACTION)
    dir_p = pool_mod.Pool._from_engine(eng_dir, search_path=None, pool_mode=PoolMode.DIRECT)
    dual = dual_mod.DualPool.__new__(dual_mod.DualPool)
    dual._tx, dual._direct = tx_p, dir_p
    d_task = asyncio.create_task(dual.close(grace=5.0))
    await asyncio.sleep(0.01)
    d_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await d_task
    assert ctx_conn.is_closed is True
    assert dir_conn.is_closed is True
