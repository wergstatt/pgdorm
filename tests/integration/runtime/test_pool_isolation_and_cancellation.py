import asyncio

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Cancelled query inside Transaction leaves unread wire bytes on the pinned connection, "
        "shifting subsequent query responses, swallowing COMMIT 40001 failure, and firing "
        "on_commit callbacks for a rolled-back transaction"
    ),
)
async def test_cancelled_query_in_transaction_cannot_shift_responses_or_swallow_failed_commit(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert_many([Region(code="WS-A", name="on"), Region(code="WS-B", name="on")])
    on_commit_events: list[str] = []

    pool = await pg.Pool.connect(dorm_db.dsn, max_size=2)
    shifted: tuple[object, ...] | None = None

    async def _run_conflicting_tx() -> None:
        nonlocal shifted
        async with pool.transaction(isolation=pg.enums.IsolationLevel.SERIALIZABLE) as tx1:
            tx1.on_commit(lambda: on_commit_events.append("committed"))
            _ = await tx1.all(pg.select(Region).where(Region.name == "on"))
            await tx1.execute(pg.update(Region).set(name="off").where(Region.code == "WS-A"))

            async with pool.transaction(isolation=pg.enums.IsolationLevel.SERIALIZABLE) as tx2:
                _ = await tx2.all(pg.select(Region).where(Region.name == "on"))
                await tx2.execute(pg.update(Region).set(name="off").where(Region.code == "WS-B"))

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(
                    tx1.one(pg.select_expr(pg.func("pg_sleep", 0.2), pg.lit("CANCELLED_ROW"))),
                    timeout=0.04,
                )

            shifted = await tx1.one(pg.select_expr(pg.lit("FRESH_ROW")))

    try:
        with pytest.raises((pg.RetryablePgError, RuntimeError)):
            await _run_conflicting_tx()

        assert shifted == ("FRESH_ROW",)
        assert on_commit_events == []
        row_a = await pool.one(pg.select(Region).where(Region.code == "WS-A"))
        assert row_a.name == "on"
    finally:
        await pool.close()


@pytest.mark.pool_mode("direct")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "Per-query .timeout(...) inside a transaction emits session-scoped RESET "
        "statement_timeout, erasing after_connect session timeouts and transaction "
        "local_settings timeouts to '0'"
    ),
)
async def test_query_timeout_in_transaction_preserves_session_and_local_statement_timeout(
    dorm_db: TestDB,
) -> None:
    async def _configure_session_timeout(conn: pgt.Connection) -> None:
        await conn.set_config("statement_timeout", "60ms")

    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pg.enums.PoolMode.DIRECT,
        after_connect=_configure_session_timeout,
    )
    try:
        before = await pool.one(
            pg.select_expr(pg.func("current_setting", pg.lit("statement_timeout")))
        )
        assert before == ("60ms",)

        async with pool.transaction(local_settings={"statement_timeout": "40ms"}) as tx:
            await tx.one(pg.select_expr(pg.lit(1)).timeout(0.5))
            during = await tx.one(
                pg.select_expr(pg.func("current_setting", pg.lit("statement_timeout")))
            )
            assert during == ("40ms",)

        after = await pool.one(
            pg.select_expr(pg.func("current_setting", pg.lit("statement_timeout")))
        )
        assert after == ("60ms",)
    finally:
        await pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Per-query .timeout(...) is ignored by Pool.pipeline(), Pool.stream(), and "
        "Transaction.stream(), allowing slow statements to complete instead of raising 57014"
    ),
)
async def test_query_timeout_enforced_in_pool_pipeline_and_streams(
    dorm_db: TestDB,
) -> None:
    slow = pg.select_expr(pg.func("pg_sleep", 0.15)).timeout(0.03)

    with pytest.raises(pg.QueryCanceledError) as pipe_exc:
        async with dorm_db.pipeline() as pipe:
            pipe.add(slow)
    assert pipe_exc.value.sqlstate == "57014"

    with pytest.raises(pg.QueryCanceledError) as pool_stream_exc:
        async for _ in dorm_db.stream(slow):
            pass
    assert pool_stream_exc.value.sqlstate == "57014"

    async def _run_tx_stream() -> None:
        async with dorm_db.transaction() as tx:
            async for _ in tx.stream(slow):
                pass

    with pytest.raises(pg.QueryCanceledError) as tx_stream_exc:
        await _run_tx_stream()
    assert tx_stream_exc.value.sqlstate == "57014"
