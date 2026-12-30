import asyncio
import gc
import os
import time
import tracemalloc

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _backend_activity(pool: pgd.Pool, pid: int) -> tuple[str | None, str | None] | None:
    act = pgd.select_from_func(
        pgd.func("pg_stat_get_activity", pgd.cast(pid, pgd.types.Int4)),
        alias="act",
    )
    rows = await pool.all(
        act.columns(
            act.col("state", str),
            act.col("query", str),
        )
    )
    if not rows:
        return None
    state, query = rows[0]
    return (
        state if isinstance(state, str) else None,
        query if isinstance(query, str) else None,
    )


async def _wait_for_active_sleep(observer: pgd.Pool, pid: int, *, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        info = await _backend_activity(observer, pid)
        if info is not None and info[0] == "active" and info[1] and "pg_sleep" in info[1]:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"Backend pid={pid} never entered active pg_sleep state within {timeout_s}s"
    )


async def _wait_for_sleep_gone(observer: pgd.Pool, pid: int, *, timeout_s: float = 5.0) -> float:
    start = time.monotonic()
    deadline = start + timeout_s
    while time.monotonic() < deadline:
        info = await _backend_activity(observer, pid)
        if info is None or info[0] != "active" or not info[1] or "pg_sleep" not in info[1]:
            return time.monotonic() - start
        await asyncio.sleep(0.02)
    raise AssertionError(f"Backend pid={pid} still running pg_sleep after {timeout_s}s")


@pytest.mark.pool_mode("direct")
async def test_cancel_request_terminates_backend_query_and_preserves_pool_health(
    dorm_db: TestDB,
) -> None:
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1, pool_mode=pgd.enums.PoolMode.DIRECT)
    try:
        pid = await pool.scalar(pgd.select_expr(pgd.func("pg_backend_pid", returns=int)))
        slow_task = asyncio.create_task(pool.scalar(pgd.select_expr(pgd.func("pg_sleep", 10.0))))
        await _wait_for_active_sleep(dorm_db, pid)

        slow_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow_task

        stop_elapsed = await _wait_for_sleep_gone(dorm_db, pid, timeout_s=5.0)
        assert stop_elapsed < 5.0

        # Pool immediately recovers with a healthy connection and zero leaks.
        assert await pool.scalar(pgd.select_expr(pgd.lit(42))) == 42
        stats = pool.stats()
        assert stats.connections_in_use == 0
        assert stats.connections_idle <= stats.max_size
    finally:
        await pool.close()


@pytest.mark.pool_mode("direct")
async def test_mid_pool_backend_termination_evicts_and_recovers(dorm_db: TestDB) -> None:
    pool_size = 3
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=pool_size,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(test_before_acquire=True),
    )
    try:
        barrier = asyncio.Barrier(pool_size)

        async def _grab_pid() -> int:
            async with pool.transaction() as tx:
                pid = await tx.scalar(pgd.select_expr(pgd.func("pg_backend_pid", returns=int)))
                await barrier.wait()
                return pid

        killed_pids = set(await asyncio.gather(*(_grab_pid() for _ in range(pool_size))))
        assert len(killed_pids) == pool_size
        assert pool.stats().connections_in_use == 0

        # Terminate every pooled backend session externally via pg_terminate_backend.
        for pid in killed_pids:
            terminated = await dorm_db.scalar(
                pgd.select_expr(
                    pgd.func("pg_terminate_backend", pgd.cast(pid, pgd.types.Int4), returns=bool)
                )
            )
            assert terminated is True

        # Wait briefly for PostgreSQL backends to exit so sockets are genuinely dead.
        await asyncio.sleep(0.05)

        # Pool evicts dead sockets and serves concurrent queries cleanly on fresh backends.
        async def _post_recovery_tx(idx: int) -> int:
            async with pool.transaction() as tx:
                val = await tx.scalar(pgd.select_expr(pgd.lit(idx)))
                assert val == idx
                return await tx.scalar(pgd.select_expr(pgd.func("pg_backend_pid", returns=int)))

        new_pids = set(await asyncio.gather(*(_post_recovery_tx(i) for i in range(pool_size * 2))))
        assert new_pids.isdisjoint(killed_pids)
        stats = pool.stats()
        assert stats.connections_in_use == 0
        assert stats.connections_closed >= pool_size
    finally:
        await pool.close()

    # Also verify zero-RTT dead-socket eviction when test_before_acquire=False (default):
    # warm 5 idle connections, terminate all 5 backends, and verify all operation types succeed
    # immediately without any WireTransportError or retry.
    lazy_size = 5
    lazy_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=lazy_size,
        pool_mode=pgd.enums.PoolMode.DIRECT,
    )
    try:
        lazy_barrier = asyncio.Barrier(lazy_size)

        async def _warm_lazy_pid() -> int:
            async with lazy_pool.transaction() as tx:
                pid = await tx.scalar(pgd.select_expr(pgd.func("pg_backend_pid", returns=int)))
                await lazy_barrier.wait()
                return pid

        lazy_pids = set(await asyncio.gather(*(_warm_lazy_pid() for _ in range(lazy_size))))
        assert len(lazy_pids) == lazy_size
        assert lazy_pool.stats().connections_idle == lazy_size

        for pid in lazy_pids:
            terminated = await dorm_db.scalar(
                pgd.select_expr(
                    pgd.func("pg_terminate_backend", pgd.cast(pid, pgd.types.Int4), returns=bool)
                )
            )
            assert terminated is True
        await asyncio.sleep(0.05)

        # Every operation path succeeds on the very first attempt with zero WireTransportError.
        rows = await lazy_pool.all(pgd.select(Region).order_by(Region.code.asc()))
        assert isinstance(rows, list)
        ins = await lazy_pool.insert(Region(code="Z-REC", name="Recovered"))
        assert ins.code == "Z-REC"
        async with lazy_pool.pipeline() as pipe:
            h_pid = pipe.scalar(pgd.select_expr(pgd.func("pg_backend_pid", returns=int)))
        assert h_pid.scalar() not in lazy_pids
        streamed = [
            chunk
            async for chunk in lazy_pool.stream(pgd.select(Region).order_by(Region.code.asc()))
        ]
        assert any(r.code == "Z-REC" for chunk in streamed for r in chunk)
        raw_json = await lazy_pool.json(pgd.select(Region).order_by(Region.code.asc()))
        assert b"Z-REC" in raw_json
        async with lazy_pool.transaction() as tx:
            assert await tx.scalar(pgd.select_expr(pgd.lit(7))) == 7
        assert lazy_pool.stats().connections_closed >= lazy_size
        assert lazy_pool.stats().connections_in_use == 0

        # LISTEN / NOTIFY continues working alongside zero-RTT socket probing.
        ch = pgd.Channel("pool_probe_ch", str)
        async with lazy_pool.listen(ch) as listener:
            await lazy_pool.notify(ch, "alive")
            note = await listener.recv(timeout=2.0)
            assert isinstance(note, pgd.runtime.Notification)
            assert note.payload == "alive"
    finally:
        await lazy_pool.close()


@pytest.mark.pool_mode("direct")
async def test_bounded_concurrent_soak_memory_pool_and_prepared_cache(dorm_db: TestDB) -> None:
    tx_count = int(os.environ.get("PGDORM_SOAK_TXS", "2000"))
    concurrency = 16
    pool_size = 6
    max_queries_per_conn = 250

    codes = [f"SOAK-{i:02d}" for i in range(concurrency)]
    await dorm_db.insert([Region(code=c, name=f"init-{i}") for i, c in enumerate(codes)])

    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=pool_size,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(max_queries=max_queries_per_conn),
    )
    was_tracing = tracemalloc.is_tracing()
    try:
        sel_region = pgd.prepare(pgd.select(Region).where(Region.code == pgd.param("code", str)))

        async def _run_batch(worker_id: int, iterations: int, *, offset: int) -> None:
            code = codes[worker_id]
            for step in range(iterations):
                async with pool.transaction() as tx:
                    row = await tx.one(sel_region.bind(code=code))
                    assert row.code == code
                    updated = await tx.one(
                        pgd.update(Region)
                        .set(name=f"w{worker_id}-{offset + step}")
                        .where(Region.code == code)
                        .returning(Region.region_id, Region.name)
                    )
                    assert updated[0] == row.region_id

        # Warm up pool, prepared statements, and Python caches before measuring heap delta.
        await asyncio.gather(*(_run_batch(w, 8, offset=0) for w in range(concurrency)))

        if not was_tracing:
            tracemalloc.start()
        gc.collect()
        mem_before, _ = tracemalloc.get_traced_memory()

        base_per_worker, rem = divmod(tx_count, concurrency)
        await asyncio.gather(
            *(
                _run_batch(w, base_per_worker + (1 if w < rem else 0), offset=100)
                for w in range(concurrency)
            )
        )

        gc.collect()
        mem_after, _ = tracemalloc.get_traced_memory()
        heap_growth = mem_after - mem_before

        stats = pool.stats()
        total_txs = tx_count + concurrency * 8
        assert stats.connections_in_use == 0
        assert stats.connections_idle <= pool_size
        assert stats.connections_closed >= 1
        assert stats.errors_total == 0
        # Both SELECT and UPDATE hit the prepared cache on every tx after 1st prepare per conn;
        # BEGIN/COMMIT are uncacheable (2 per tx), so misses are strictly bounded.
        assert stats.prepared_hits >= total_txs * 2 - stats.connections_opened * 4
        assert stats.prepared_misses <= total_txs * 2 + stats.connections_opened * 8
        # Verify server-side per-connection prepared statement cache stays tiny & bounded.
        prep_srf = pgd.select_from_func(pgd.func("pg_prepared_statement"), alias="ps")
        prepared_names = await pool.all(prep_srf.columns(prep_srf.col("name", str)))
        assert len(prepared_names) <= 8
        assert heap_growth < 8 * 1024 * 1024, (
            f"Unexpected Python heap growth during {tx_count}-tx soak: {heap_growth} bytes"
        )
    finally:
        if not was_tracing and tracemalloc.is_tracing():
            tracemalloc.stop()
        await pool.close()
