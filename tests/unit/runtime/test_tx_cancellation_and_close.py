"""Unit tests for cancellation propagation during cleanup, COMMIT shielding, and pool close."""

import asyncio
import importlib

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
