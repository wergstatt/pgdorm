import asyncio
import contextlib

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
