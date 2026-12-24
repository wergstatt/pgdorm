import asyncio

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_write_cte_returning_non_binary_oid_executes_once_on_cold_prepare(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="CTE-1", name="Alpha"))

    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        cte = pgd.cte(
            "upd",
            pgd.update(Region)
            .set(name=pgd.func("concat", Region.name, pgd.lit("!")))
            .where(Region.code == "CTE-1")
            .returning(Region.code, Region.name),
        )
        stmt = pgd.with_(
            cte,
            query=pgd.select(cte).columns(
                cte[Region.code],
                cte[Region.name],
                pgd.func("to_tsvector", cte[Region.name]),
            ),
        )
        rows = await pool.all(stmt)
        assert len(rows) == 1
        assert rows[0][1] == "Alpha!"

        stored = await pool.one(pgd.select(Region).where(Region.code == "CTE-1"))
        assert stored.name == "Alpha!"
    finally:
        await pool.close()


async def test_non_binary_oid_in_transaction_first_query_and_pipeline_decodes_accurately(
    dorm_db: TestDB,
) -> None:
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        mac_query = pgd.select_expr(pgd.cast(pgd.lit("41:42:43:44:45:46"), "macaddr", returns=str))
        tsv_query = pgd.select_expr(pgd.func("to_tsvector", pgd.lit("hello world")))

        async with pool.transaction() as tx:
            (mac_val,) = await tx.one(mac_query)
        assert mac_val == "41:42:43:44:45:46"

        async with pool.transaction() as tx:
            (tsv_val,) = await tx.one(tsv_query)
        assert tsv_val == "'hello':1 'world':2"
    finally:
        await pool.close()


async def test_active_tx_stream_drains_before_savepoint_and_followup_query(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert_many([Region(code=f"ST-{i}", name=f"Stream {i}") for i in range(6)])

    async with dorm_db.transaction() as tx:
        stream = tx.stream(pgd.select(Region).order_by(Region.region_id.asc()), batch_size=2)
        first_batch = await anext(stream)
        assert len(first_batch) == 2

        async with tx.savepoint():
            assert await tx.one(pgd.select_expr(pgd.lit(7))) == (7,)

    async with dorm_db.transaction() as tx:
        stream2 = tx.stream(pgd.select(Region).order_by(Region.region_id.asc()), batch_size=2)
        first_batch2 = await anext(stream2)
        assert len(first_batch2) == 2

        all_regions = await tx.all(pgd.select(Region).order_by(Region.region_id.asc()))
        assert len(all_regions) == 6


async def test_tx_pipeline_lru_eviction_does_not_close_in_batch_statement(
    dorm_db: TestDB,
) -> None:
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        async with pool.pipeline() as pipe:
            for i in range(256):
                pipe.add(pgd.select_expr(pgd.lit(i)).tag(f"cache.warm_{i}"))

        async with pool.transaction() as tx, tx.pipeline() as pipe:
            first_handle = pipe.add(pgd.select_expr(pgd.lit(0)).tag("cache.warm_0"))
            for j in range(256):
                pipe.add(pgd.select_expr(pgd.lit(j)).tag(f"cache.evict_{j}"))

        assert first_handle.one() == (0,)
    finally:
        await pool.close()


@pytest.mark.pool_mode("direct")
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
