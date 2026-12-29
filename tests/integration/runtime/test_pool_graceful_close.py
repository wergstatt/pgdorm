"""Live integration tests for graceful Pool/ReadPool/DualPool shutdown (`close(grace=...)`)."""

import asyncio
import time

import pytest

import pgdorm as pgd
from pgdorm.runtime import DualPool, ReadPool, WireTransportError
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_pool_close_drains_inflight_queries_and_txs_while_rejecting_waiters(
    dorm_db: TestDB,
) -> None:
    """`close()` lets active writes/queries finish, rejects queued waiters, and returns quickly."""
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=4, search_path="core")
    started = asyncio.Barrier(5)

    async def _write_tx(code: str) -> str:
        async with pool.transaction() as tx:
            await tx.execute(pgd.insert(Region).values(Region(code=code, name="graceful")))
            await started.wait()
            await asyncio.sleep(0.12)
            await tx.execute(pgd.update(Region).set(name="committed").where(Region.code == code))
        return code

    async def _read_query(tag: int) -> int:
        async with pool.transaction(read_only=True) as tx:
            await tx.scalar(pgd.select_expr(pgd.lit(tag)))
            await started.wait()
            _, val = await tx.one(pgd.select_expr(pgd.func("pg_sleep", 0.12), pgd.lit(tag)))
            assert val == tag
            return tag

    tx1 = asyncio.create_task(_write_tx("CL-TX1"))
    tx2 = asyncio.create_task(_write_tx("CL-TX2"))
    q1 = asyncio.create_task(_read_query(1))
    q2 = asyncio.create_task(_read_query(2))

    # Wait until all 4 pool slots are occupied, then enqueue 2 waiters.
    await started.wait()
    w1 = asyncio.create_task(pool.scalar(pgd.select_expr(pgd.lit(10))))
    w2 = asyncio.create_task(pool.scalar(pgd.select_expr(pgd.lit(20))))
    await asyncio.sleep(0.02)

    t0 = time.monotonic()
    await pool.close()
    close_elapsed = time.monotonic() - t0

    assert await asyncio.gather(tx1, tx2, q1, q2) == ["CL-TX1", "CL-TX2", 1, 2]
    for w in (w1, w2):
        with pytest.raises(WireTransportError, match="Pool is closed"):
            await w
    assert close_elapsed < 3.0
    assert pool.stats().connections_open == 0

    rows = await dorm_db.all(
        pgd.select(Region).where(Region.code.in_any(["CL-TX1", "CL-TX2"])).order_by(Region.code)
    )
    assert [(r.code, r.name) for r in rows] == [("CL-TX1", "committed"), ("CL-TX2", "committed")]


async def test_pool_read_pool_and_dual_pool_close_grace_expiry_and_aexit(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """`grace` bounds shutdown wait across Pool, ReadPool, DualPool, and `async with` exits."""
    # 1. Grace expiry force-closes a stuck transaction promptly.
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1, search_path="core")
    held = asyncio.Event()

    async def _long_tx() -> None:
        async with pool.transaction() as tx:
            await tx.scalar(pgd.select_expr(pgd.lit(1)))
            held.set()
            await tx.scalar(pgd.select_expr(pgd.func("pg_sleep", 5.0)))

    long_task = asyncio.create_task(_long_tx())
    await asyncio.wait_for(held.wait(), timeout=3.0)
    await asyncio.sleep(0.03)
    t0 = time.monotonic()
    await pool.close(grace=0.15)
    assert time.monotonic() - t0 < 1.5
    with pytest.raises(WireTransportError):
        await long_task

    # 2. ReadPool and DualPool accept `grace=` and drain cleanly.
    ro = await ReadPool.connect(dorm_db.dsn, max_size=1, search_path="core")
    ro_task = asyncio.create_task(ro.one(pgd.select_expr(pgd.func("pg_sleep", 0.08), pgd.lit(7))))
    await asyncio.sleep(0.02)
    await ro.close(grace=2.0)
    assert (await ro_task)[1] == 7

    db_name = dorm_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else dorm_db.dsn
    )
    dual = await DualPool.connect(dorm_db.dsn, direct_dsn, tx_max_size=1, direct_max_size=1)
    d_task = asyncio.create_task(dual.one(pgd.select_expr(pgd.func("pg_sleep", 0.08), pgd.lit(9))))
    await asyncio.sleep(0.02)
    await dual.close(grace=2.0)
    assert (await d_task)[1] == 9

    # 3. `async with` exit on exception waits for in-flight write; 2nd cancellation cuts it short.
    bg_write: asyncio.Task[str] | None = None
    write_started = asyncio.Event()

    async def _aexit_with_error() -> None:
        nonlocal bg_write
        async with await pgd.Pool.connect(dorm_db.dsn, max_size=2, search_path="core") as p:

            async def _bg() -> str:
                async with p.transaction() as tx:
                    await tx.execute(pgd.insert(Region).values(Region(code="CL-EXC", name="ok")))
                    write_started.set()
                    await asyncio.sleep(0.08)
                return "done"

            bg_write = asyncio.create_task(_bg())
            await write_started.wait()
            raise ValueError("block failed")

    with pytest.raises(ValueError, match="block failed"):
        await _aexit_with_error()
    assert bg_write is not None
    assert await bg_write == "done"
    assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CL-EXC")) is not None

    # 4. First cancellation exits block & waits in __aexit__; second cancellation aborts wait.
    stuck_started = asyncio.Event()
    bg_stuck: asyncio.Task[None] | None = None

    async def _aexit_double_cancel() -> None:
        nonlocal bg_stuck
        async with await pgd.Pool.connect(dorm_db.dsn, max_size=1, search_path="core") as p:

            async def _stuck() -> None:
                async with p.transaction() as tx:
                    await tx.scalar(pgd.select_expr(pgd.lit(1)))
                    stuck_started.set()
                    await tx.scalar(pgd.select_expr(pgd.func("pg_sleep", 5.0)))

            bg_stuck = asyncio.create_task(_stuck())
            await stuck_started.wait()
            await asyncio.sleep(5.0)

    outer = asyncio.create_task(_aexit_double_cancel())
    await asyncio.wait_for(stuck_started.wait(), timeout=3.0)
    await asyncio.sleep(0.03)
    outer.cancel()
    await asyncio.sleep(0.05)
    # Still waiting in __aexit__ grace after 1st cancellation!
    assert not outer.done()
    # Second cancellation immediately ends the wait and force-closes.
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(outer, timeout=1.5)
    assert bg_stuck is not None
    with pytest.raises(WireTransportError):
        await bg_stuck
