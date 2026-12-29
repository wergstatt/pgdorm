import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.runtime import TxOptions
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_cancelled_query_in_transaction_cannot_shift_responses_or_swallow_failed_commit(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert_many([Region(code="WS-A", name="on"), Region(code="WS-B", name="on")])
    on_commit_events: list[str] = []

    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=2)

    async def _run_conflicting_tx() -> None:
        async with pool.transaction(
            TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
        ) as tx1:
            tx1.on_commit(lambda: on_commit_events.append("committed"))
            _ = await tx1.all(pgd.select(Region).where(Region.name == "on"))
            await tx1.execute(pgd.update(Region).set(name="off").where(Region.code == "WS-A"))

            async with pool.transaction(
                TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
            ) as tx2:
                _ = await tx2.all(pgd.select(Region).where(Region.name == "on"))
                await tx2.execute(pgd.update(Region).set(name="off").where(Region.code == "WS-B"))

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(
                    tx1.one(pgd.select_expr(pgd.func("pg_sleep", 2.0), pgd.lit("CANCELLED_ROW"))),
                    timeout=0.04,
                )

            await tx1.one(pgd.select_expr(pgd.lit("FRESH_ROW")))

    try:
        with pytest.raises(pgd.errors.InFailedSqlTransactionError):
            await _run_conflicting_tx()

        fresh = await pool.one(pgd.select_expr(pgd.lit("FRESH_ROW")))
        assert fresh == ("FRESH_ROW",)
        assert on_commit_events == []
        row_a = await pool.one(pgd.select(Region).where(Region.code == "WS-A"))
        assert row_a.name == "on"
    finally:
        await pool.close()


@pytest.mark.pool_mode("direct")
async def test_query_timeout_in_transaction_preserves_session_and_local_statement_timeout(
    dorm_db: TestDB,
) -> None:
    async def _configure_session_timeout(conn: pgt.Connection) -> None:
        await conn.set_config("statement_timeout", "60ms")

    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(after_connect=_configure_session_timeout),
    )
    try:
        before = await pool.one(
            pgd.select_expr(pgd.func("current_setting", pgd.lit("statement_timeout")))
        )
        assert before == ("60ms",)

        async with pool.transaction(TxOptions(local_settings={"statement_timeout": "40ms"})) as tx:
            await tx.one(pgd.select_expr(pgd.lit(1)).timeout(0.5))
            during = await tx.one(
                pgd.select_expr(pgd.func("current_setting", pgd.lit("statement_timeout")))
            )
            assert during == ("40ms",)

        after = await pool.one(
            pgd.select_expr(pgd.func("current_setting", pgd.lit("statement_timeout")))
        )
        assert after == ("60ms",)
    finally:
        await pool.close()


async def test_query_timeout_enforced_in_pool_pipeline_and_streams(
    dorm_db: TestDB,
) -> None:
    slow = pgd.select_expr(pgd.func("pg_sleep", 0.15)).timeout(0.03)

    with pytest.raises(pgd.errors.QueryCanceledError) as pipe_exc:
        async with dorm_db.pipeline() as pipe:
            pipe.add(slow)
    assert pipe_exc.value.sqlstate == "57014"

    with pytest.raises(pgd.errors.QueryCanceledError) as pool_stream_exc:
        async for _ in dorm_db.stream(slow):
            pass
    assert pool_stream_exc.value.sqlstate == "57014"

    async def _run_tx_stream() -> None:
        async with dorm_db.transaction() as tx:
            async for _ in tx.stream(slow):
                pass

    with pytest.raises(pgd.errors.QueryCanceledError) as tx_stream_exc:
        await _run_tx_stream()
    assert tx_stream_exc.value.sqlstate == "57014"


async def test_pool_stream_close_cancellation_never_leaks_connection_or_idle_tx(
    dorm_db: TestDB,
) -> None:
    """Cancelling `Pool.stream()` across close timings never leaks conns or idle transactions."""
    from tests.test_support.model_fixtures import PgStatActivity

    await dorm_db.insert_many([Region(code=f"SC-{i:03d}", name=f"r-{i}") for i in range(64)])
    query = pgd.select(Region).order_by(Region.region_id)

    for scoped in (False, True):
        pool = await pgd.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            config=pgd.PoolConfig(acquire_timeout=1.5),
        )
        target = pool.as_role(pgd.Role("postgres")) if scoped else pool
        try:
            # Warm the single connection so the cancellation sweep hits open-stream & aclose paths.
            assert await target.scalar(pgd.select_expr(pgd.lit(1))) == 1

            async def _first_batch_then_close(
                src: pgd.Pool | pgd.runtime.ScopedPool,
            ) -> list[Region]:
                async with contextlib.aclosing(src.stream(query, batch_size=4)) as stream:
                    async for batch in stream:
                        return batch
                return []

            for step in range(40):
                delay = 0.0001 * (step + 1)
                task = asyncio.create_task(_first_batch_then_close(target))
                await asyncio.sleep(delay)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                assert pool.stats().connections_in_use == 0

            # Pool with max_size=1 must immediately serve new queries without PoolTimeoutError.
            assert await target.scalar(pgd.select_expr(pgd.lit(42))) == 42
            assert pool.stats().connections_in_use == 0

            # Verify zero backends remain stuck `idle in transaction` for this database.
            idle_tx = await dorm_db.all(
                pgd.select(PgStatActivity)
                .columns(PgStatActivity.pid, PgStatActivity.state)
                .where(
                    PgStatActivity.datname == pgd.func("current_database"),
                    PgStatActivity.state.like("idle in transaction%"),
                )
                .allow_seq_scan(reason="pg_stat_activity leak check")
            )
            assert idle_tx == [], (
                f"Leaked idle-in-transaction backends (scoped={scoped}): {idle_tx}"
            )
        finally:
            await pool.close()


async def test_tx_stream_interrupted_by_other_statement_raises_and_rolls_back(
    dorm_db: TestDB,
) -> None:
    """Running any statement inside an active `tx.stream()` loop raises `StreamInterruptedError`."""
    from collections.abc import Awaitable, Callable

    await dorm_db.insert_many([Region(code=f"SI-{i:02d}", name="pending") for i in range(12)])
    stream_q = pgd.select(Region).where(Region.code.like("SI-%")).order_by(Region.region_id)

    async def _run_with(
        action: Callable[[pgd.Transaction, list[Region]], Awaitable[object]],
    ) -> None:
        async with dorm_db.transaction() as tx:
            async for batch in tx.stream(stream_q, batch_size=3):
                await action(tx, batch)

    async def _do_read(tx: pgd.Transaction, _batch: list[Region]) -> object:
        return await tx.all(pgd.select(Region).where(Region.code == "SI-00"))

    async def _do_write(tx: pgd.Transaction, batch: list[Region]) -> object:
        ids = [r.region_id for r in batch]
        return await tx.execute(
            pgd.update(Region).set(name="done").where(Region.region_id.in_any(ids))
        )

    async def _do_pipeline(tx: pgd.Transaction, _batch: list[Region]) -> object:
        async with tx.pipeline() as pipe:
            pipe.add(pgd.select_expr(pgd.lit(1)))
        return None

    async def _do_savepoint(tx: pgd.Transaction, _batch: list[Region]) -> object:
        async with tx.savepoint():
            await tx.scalar(pgd.select_expr(pgd.lit(1)))
        return None

    async def _do_second_stream(tx: pgd.Transaction, _batch: list[Region]) -> object:
        async for _inner in tx.stream(stream_q, batch_size=6):
            pass
        return None

    for action in (_do_read, _do_write, _do_pipeline, _do_savepoint, _do_second_stream):
        with pytest.raises(pgd.errors.StreamInterruptedError):
            await _run_with(action)

    # Partial write from `_do_write` was rolled back when `StreamInterruptedError` aborted the tx.
    done_rows = await dorm_db.all(
        pgd.select(Region).where(Region.code.like("SI-%"), Region.name == "done")
    )
    assert done_rows == []

    # Leaving the loop early with `break` and then using the transaction still commits cleanly.
    async with dorm_db.transaction() as tx:
        first_batch: list[Region] = []
        async for batch in tx.stream(stream_q, batch_size=3):
            first_batch = batch
            break
        assert len(first_batch) == 3
        await tx.execute(
            pgd.update(Region)
            .set(name="broken_out")
            .where(Region.region_id == first_batch[0].region_id)
        )
    updated = await dorm_db.one(pgd.select(Region).where(Region.code == first_batch[0].code))
    assert updated.name == "broken_out"


async def test_concurrent_mixed_statements_on_single_transaction_serialize_cleanly(
    dorm_db: TestDB,
) -> None:
    """Concurrent `asyncio.gather()` of 10 mixed statements on one transaction never hangs."""
    await dorm_db.insert_many(
        [Region(code="CG-00", name="seed"), Region(code="CG-01", name="seed")]
    )

    async def _run_pipeline(tx: pgd.Transaction) -> int:
        async with tx.pipeline() as pipe:
            h = pipe.add(pgd.select_expr(pgd.lit(99)))
        return int(h.one()[0])

    async def _run_savepoint(tx: pgd.Transaction) -> int:
        async with tx.savepoint():
            val = await tx.scalar(pgd.select_expr(pgd.lit(7)))
        return int(val or 0)

    async def _run_gather() -> None:
        async with dorm_db.transaction() as tx:
            results = await asyncio.wait_for(
                asyncio.gather(
                    tx.all(pgd.select(Region).where(Region.code.like("CG-%"))),
                    tx.one(pgd.select(Region).where(Region.code == "CG-00")),
                    tx.scalar(pgd.select_expr(pgd.lit(123))),
                    tx.insert(Region(code="CG-INS", name="inserted")),
                    tx.execute(
                        pgd.update(Region).set(name="updated").where(Region.code == "CG-01")
                    ),
                    tx.copy_in(Region, [Region(code="CG-CP1", name="copied")]),
                    tx.explain(pgd.select(Region).where(Region.code == "CG-00")),
                    _run_pipeline(tx),
                    tx.set_local("application_name", "gather_tx"),
                    _run_savepoint(tx),
                ),
                timeout=5.0,
            )
            assert results[2] == 123
            assert results[5] == 1
            assert results[7] == 99
            assert results[9] == 7

    await _run_gather()
    codes = {r.code for r in await dorm_db.all(pgd.select(Region).where(Region.code.like("CG-%")))}
    assert {"CG-00", "CG-01", "CG-INS", "CG-CP1"} <= codes

    # Also verify concurrent gather with SQL coverage probing active (`run_probed_in_tx`).
    with pgd.runtime.SqlCoverageRecorder():
        async with dorm_db.transaction() as tx_cov:
            cov_res = await asyncio.wait_for(
                asyncio.gather(
                    tx_cov.all(pgd.select(Region).where(Region.code == "CG-00")),
                    tx_cov.all(pgd.select(Region).where(Region.code == "CG-01")),
                    tx_cov.scalar(pgd.select_expr(pgd.lit(55))),
                ),
                timeout=5.0,
            )
            assert cov_res[2] == 55


async def test_cancelling_waiting_task_on_transaction_does_not_affect_other_tasks(
    dorm_db: TestDB,
) -> None:
    """Cancelling a task waiting on a busy transaction leaves active/other tasks unaffected."""
    async with dorm_db.transaction() as tx:
        t1 = asyncio.create_task(
            tx.one(pgd.select_expr(pgd.func("pg_sleep", 0.08), pgd.lit("t1_ok")))
        )
        # Let t1 acquire tx._op_lock and hit PostgreSQL before queuing t2 and t3.
        await asyncio.sleep(0.015)
        t2 = asyncio.create_task(tx.insert(Region(code="CW-CANCEL", name="should_not_run")))
        t3 = asyncio.create_task(tx.insert(Region(code="CW-KEEP", name="must_commit")))
        await asyncio.sleep(0.005)
        t2.cancel()

        with pytest.raises(asyncio.CancelledError):
            await t2
        res1, res3 = await asyncio.wait_for(asyncio.gather(t1, t3), timeout=5.0)
        assert res1[1] == "t1_ok"
        assert res3.code == "CW-KEEP"

    kept = await dorm_db.all(pgd.select(Region).where(Region.code.like("CW-%")))
    assert [r.code for r in kept] == ["CW-KEEP"]


async def _assert_fetch_or_interrupted(
    rows: AsyncIterator[list[Region]],
    fetch_res: list[Region] | BaseException,
) -> None:
    if isinstance(fetch_res, BaseException):
        assert isinstance(fetch_res, pgd.errors.StreamInterruptedError)
        return
    assert len(fetch_res) == 1
    with pytest.raises(pgd.errors.StreamInterruptedError):
        await anext(rows)


async def test_concurrent_operations_during_tx_stream_start_and_fetch_never_deadlock(
    dorm_db: TestDB,
) -> None:
    """Running a query, pipeline, or COMMIT concurrently with `tx.stream()` never deadlocks."""
    await dorm_db.insert_many([Region(code=f"CS-{i:02d}", name="stream") for i in range(6)])
    q = pgd.select(Region).where(Region.code.like("CS-%")).order_by(Region.region_id)

    async def _run_pipeline(tx: pgd.Transaction) -> int:
        async with tx.pipeline() as pipe:
            h = pipe.scalar(
                pgd.select(Region).columns(pgd.fn.count()).where(Region.code.like("CS-%"))
            )
        return int(h.scalar() or 0)

    async def _next_batch(rows: AsyncIterator[list[Region]]) -> list[Region]:
        return await anext(rows)

    # 1. Concurrent tx.all() while stream is starting AND while fetching a later batch.
    async def _race_query(*, prime_first: bool) -> None:
        async with dorm_db.transaction() as tx:
            rows = tx.stream(q, batch_size=1)
            if prime_first:
                assert len(await anext(rows)) == 1
            fetch = asyncio.create_task(_next_batch(rows))
            await asyncio.sleep(0)
            fetch_res, all_res = await asyncio.gather(fetch, tx.all(q), return_exceptions=True)
            assert not isinstance(all_res, BaseException)
            assert len(all_res) == 6
            await _assert_fetch_or_interrupted(rows, fetch_res)

    await asyncio.wait_for(_race_query(prime_first=False), timeout=5.0)
    await asyncio.wait_for(_race_query(prime_first=True), timeout=5.0)

    # 2. Concurrent tx.pipeline() while stream is starting AND while fetching.
    async def _race_pipeline(*, prime_first: bool) -> None:
        async with dorm_db.transaction() as tx:
            rows = tx.stream(q, batch_size=1)
            if prime_first:
                await anext(rows)
            fetch = asyncio.create_task(_next_batch(rows))
            await asyncio.sleep(0)
            fetch_res, pipe_res = await asyncio.gather(
                fetch, _run_pipeline(tx), return_exceptions=True
            )
            assert pipe_res == 6
            await _assert_fetch_or_interrupted(rows, fetch_res)

    await asyncio.wait_for(_race_pipeline(prime_first=False), timeout=5.0)
    await asyncio.wait_for(_race_pipeline(prime_first=True), timeout=5.0)

    # 3. Concurrent transaction COMMIT while stream is starting AND while fetching.
    async def _race_commit(*, prime_first: bool) -> None:
        fetch_task: asyncio.Task[list[Region]] | None = None
        async with dorm_db.transaction() as tx:
            rows = tx.stream(q, batch_size=1)
            if prime_first:
                await anext(rows)
            fetch_task = asyncio.create_task(_next_batch(rows))
            await asyncio.sleep(0)
        assert fetch_task is not None
        res = (await asyncio.gather(fetch_task, return_exceptions=True))[0]
        if isinstance(res, BaseException):
            assert isinstance(res, (pgd.errors.StreamInterruptedError, RuntimeError))
        else:
            assert len(res) == 1

    await asyncio.wait_for(_race_commit(prime_first=False), timeout=5.0)
    await asyncio.wait_for(_race_commit(prime_first=True), timeout=5.0)

    # Pool connection remains healthy after all concurrent stream races.
    cnt = await dorm_db.scalar(
        pgd.select(Region).columns(pgd.fn.count()).where(Region.code.like("CS-%"))
    )
    assert cnt == 6
