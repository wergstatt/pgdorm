"""Unit tests covering edge branches across query projection, runtime cleanup, and migrate."""

import asyncio
import importlib
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any, cast

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import DefaultPrivilegeObject, PoolMode, Privilege
from pgdorm.model import BoundExpr, ExprMeta
from tests.test_support.dorm import Guest

pytestmark = pytest.mark.unit


def test_item_source_col_walks_multi_hop_bound_expr_and_leftover_privs() -> None:
    proj_mod = importlib.import_module("pgdorm.query._ast._proj_infer")
    hop1 = BoundExpr(Guest.email.node, pg_type="text", meta=ExprMeta(source_col=Guest.email))
    hop2 = BoundExpr(Guest.email.node, pg_type="text", meta=ExprMeta(source_col=hop1))
    assert proj_mod.item_source_col(hop2) is Guest.email

    diff_mod = importlib.import_module("pgdorm.migrate._plan._diff")
    op_tbl = pgdm.GrantTable(
        table="region", schema="core", role="app_ro", privileges=(Privilege.SELECT,)
    )
    msg_tbl = diff_mod._format_leftover_role_priv(op_tbl, set())
    assert msg_tbl is not None
    assert "app_ro" in msg_tbl
    assert "region" in msg_tbl

    op_seq = pgdm.GrantSchemaSequences(schema="core", role="app_ro", privileges=(Privilege.USAGE,))
    msg_seq = diff_mod._format_leftover_role_priv(op_seq, set())
    assert msg_seq is not None
    assert "app_ro" in msg_seq
    assert "sequences" in msg_seq

    op_def = pgdm.AlterDefaultPrivileges(
        schema="core",
        role="app_ro",
        object_kind=DefaultPrivilegeObject.TABLES,
        privileges=(Privilege.SELECT,),
        revoke=False,
    )
    msg_def = diff_mod._format_leftover_role_priv(op_def, set())
    assert msg_def is not None
    assert "default" in msg_def
    assert "app_ro" in msg_def


async def test_runtime_stream_dual_close_cancel_on_commit_and_closed_loop_waiter() -> None:
    stream_mod = importlib.import_module("pgdorm.runtime._exec._stream")
    helpers_mod = importlib.import_module("pgdorm.runtime._exec._exec_helpers")
    read_tx_mod = importlib.import_module("pgdorm.runtime._exec._read_tx")
    dual_mod = importlib.import_module("pgdorm.runtime._pool._dual")
    engine_mod = importlib.import_module("pgdorm.runtime._primitives._engine")

    # 1. RowStream.interrupt() and aclose() when lock is None (pool-level stream).
    closed = False

    async def _gen() -> AsyncGenerator[list[int]]:
        nonlocal closed
        try:
            yield [1]
        finally:
            closed = True

    s = stream_mod.RowStream(_gen(), lock=None)
    assert await anext(s) == [1]
    await s.interrupt()
    assert closed is True
    await s.aclose()

    s_locked = stream_mod.RowStream(_gen(), lock=asyncio.Lock())
    await s_locked.aclose()

    # 2. run_on_commit_callbacks on manual CancelledError and task cancellation.
    def _manual_cancel() -> None:
        raise asyncio.CancelledError("manual")

    with pytest.raises(asyncio.CancelledError):
        await helpers_mod.run_on_commit_callbacks([_manual_cancel])

    cb_started = asyncio.Event()
    cb_gate = asyncio.Event()

    async def _blocked_cb() -> None:
        cb_started.set()
        await cb_gate.wait()

    cb_task = asyncio.create_task(helpers_mod.run_on_commit_callbacks([_blocked_cb]))
    await cb_started.wait()
    cb_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cb_task

    # 3. ReadTransaction._guarded() with a non-coroutine Awaitable when deadline already expired.
    class _MiniConn:
        tx_status = b"I"
        poisoned = False
        is_closed = False

    tx = read_tx_mod.ReadTransaction(
        cast(Any, object()),
        cast(Any, _MiniConn()),
        pool_mode=PoolMode.SESSION,
        options=pgd.TxOptions(timeout=timedelta(milliseconds=1)),
    )
    tx._deadline = -1.0
    fut: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    with pytest.raises(pgd.errors.TransactionTimeoutError):
        await tx._guarded(fut)
    fut.cancel()

    # 4. PoolEngine._notify_close_waiters skips an already-closed event loop cleanly.
    dead_loop = asyncio.new_event_loop()
    dead_loop.close()
    eng = object.__new__(engine_mod.PoolEngine)
    eng._notify_close_waiters([(dead_loop, asyncio.Event())])

    # 5. DualPool.close() cancels in-flight child close tasks and skips already-done ones on error.
    started = asyncio.Event()
    gate = asyncio.Event()

    class _SlowPool:
        async def close(self, *, grace: Any = 10.0) -> None:
            _ = grace
            started.set()
            await gate.wait()

    class _FailPool:
        async def close(self, *, grace: Any = 10.0) -> None:
            _ = grace
            await started.wait()
            raise RuntimeError("boom")

    dp_err = object.__new__(dual_mod.DualPool)
    dp_err._tx = _FailPool()
    dp_err._direct = _SlowPool()
    started.clear()
    with pytest.raises(RuntimeError, match="boom"):
        await dp_err.close(grace=1.0)


async def test_non_tx_step_retries_on_lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    non_tx_mod = importlib.import_module("pgdorm.migrate._exec._non_tx")
    wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    attempts = 0

    async def _flaky_exec(*_args: Any, **_kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise pgd.errors.PostgresError(
                "canceling statement due to lock timeout",
                fields=wt_mod.PgErrorFields(
                    sqlstate="55P03", message="canceling statement due to lock timeout"
                ),
            )

    class _AliveLease:
        async def is_alive(self, _pool: Any) -> bool:
            return True

    monkeypatch.setattr(non_tx_mod, "execute_step", _flaky_exec)
    step = pgdm.DropIndex(table="core.region", name="ix_x").compile_steps("core", online=True)[0]
    await non_tx_mod._run_non_tx_attempts(
        cast(Any, object()),
        cast(Any, object()),
        cast(Any, _AliveLease()),
        step,
        lock_policy=pgdm.LockPolicy(lock_retries=2, lock_retry_delay=0.0),
        known_indexes=frozenset(),
    )
    assert attempts == 2
