import asyncio

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Cold prepare text-format retry matches WITH statements and re-executes data-modifying "
        "CTEs returning non-binary OIDs twice, silently duplicating persisted writes"
    ),
)
async def test_write_cte_returning_non_binary_oid_executes_once_on_cold_prepare(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="CTE-1", name="Alpha"))

    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        cte = pg.cte(
            "upd",
            pg.update(Region)
            .set(name=pg.func("concat", Region.name, pg.lit("!")))
            .where(Region.code == "CTE-1")
            .returning(Region.code, Region.name),
        )
        stmt = pg.with_(
            cte,
            query=pg.select(cte).columns(
                cte.col("code"),
                cte.col("name"),
                pg.func("to_tsvector", cte.col("name")),
            ),
        )
        rows = await pool.all(stmt)
        assert len(rows) == 1
        assert rows[0][1] == "Alpha!"

        stored = await pool.one(pg.select(Region).where(Region.code == "CTE-1"))
        assert stored.name == "Alpha!"
    finally:
        await pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Cold non-binary OID fallback is skipped when pipeline length > 1 (transaction first "
        "query [BEGIN, q] or multi-query pipeline), decoding raw macaddr and tsvector binary "
        "wire bytes as corrupted UTF-8 strings"
    ),
)
async def test_non_binary_oid_in_transaction_first_query_and_pipeline_decodes_accurately(
    dorm_db: TestDB,
) -> None:
    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        mac_query = pg.select_expr(pg.cast(pg.lit("41:42:43:44:45:46"), "macaddr"))
        tsv_query = pg.select_expr(pg.func("to_tsvector", pg.lit("hello world")))

        async with pool.transaction() as tx:
            (mac_val,) = await tx.one(mac_query)
        assert mac_val == "41:42:43:44:45:46"

        async with pool.transaction() as tx:
            (tsv_val,) = await tx.one(tsv_query)
        assert tsv_val == "'hello':1 'world':2"
    finally:
        await pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Transaction.savepoint() and Transaction.copy_to_arrow() do not drain an active "
        "tx.stream(), causing wire protocol framing errors on subsequent reads"
    ),
)
async def test_active_tx_stream_drains_before_savepoint_and_copy_to_arrow(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert_many([Region(code=f"ST-{i}", name=f"Stream {i}") for i in range(6)])

    async with dorm_db.transaction() as tx:
        stream = tx.stream(pg.select(Region).order_by(Region.region_id.asc()), batch_size=2)
        first_batch = await anext(stream)
        assert len(first_batch) == 2

        async with tx.savepoint():
            assert await tx.one(pg.select_expr(pg.lit(7))) == (7,)

    async with dorm_db.transaction() as tx:
        stream2 = tx.stream(pg.select(Region).order_by(Region.region_id.asc()), batch_size=2)
        first_batch2 = await anext(stream2)
        assert len(first_batch2) == 2

        arrow_stream = await tx.copy_to_arrow(Region)
        assert arrow_stream is not None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "LRU eviction inside a 257-statement transaction pipeline emits Close(S) for statement 0's "
        "prepared statement before statement 0's Bind(S), aborting the transaction with 26000"
    ),
)
async def test_tx_pipeline_lru_eviction_does_not_close_in_batch_statement(
    dorm_db: TestDB,
) -> None:
    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        async with pool.pipeline() as pipe:
            for i in range(256):
                pipe.add(pg.select_expr(pg.lit(i)).tag(f"cache.warm_{i}"))

        async with pool.transaction() as tx, tx.pipeline() as pipe:
            first_handle = pipe.add(pg.select_expr(pg.lit(0)).tag("cache.warm_0"))
            for j in range(256):
                pipe.add(pg.select_expr(pg.lit(j)).tag(f"cache.evict_{j}"))

        assert first_handle.one() == (0,)
    finally:
        await pool.close()


@pytest.mark.pool_mode("direct")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "Listener.listen() and Listener.unlisten() execute simple queries whose read loop "
        "discards buffered NotificationResponse messages received before ReadyForQuery"
    ),
)
async def test_listener_listen_and_unlisten_preserve_buffered_notifications(
    dorm_db: TestDB,
) -> None:
    async with dorm_db.listen("dorm_events_primary") as listener:
        await dorm_db.notify("dorm_events_primary", "payload-before-subscribe")
        await asyncio.sleep(0.05)

        await listener.listen("dorm_events_secondary")
        note = await listener.recv(timeout=0.2)
        assert note is not None
        assert note.channel == "dorm_events_primary"
        assert note.payload == "payload-before-subscribe"
