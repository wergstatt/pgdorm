import asyncio
import json
from dataclasses import dataclass
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.enums import JsonMode
from pgdorm.testing import TestDB
from tests.test_support.dorm import CardPayment, FrontDeskNote, Payment, Region
from tests.test_support.factories import seed_full_dorm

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
    await dorm_db.insert([Region(code=f"ST-{i}", name=f"Stream {i}") for i in range(6)])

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
    primary_ch = pgd.Channel("dorm_events_primary")
    secondary_ch = pgd.Channel("dorm_events_secondary")
    async with dorm_db.listen(primary_ch) as listener:
        await dorm_db.notify(primary_ch, "payload-before-subscribe")
        await asyncio.sleep(0.05)

        await listener.listen(secondary_ch)
        note = await listener.recv(timeout=0.2)
        assert isinstance(note, pgd.runtime.Notification)
        assert note.channel == "dorm_events_primary"
        assert note.payload == "payload-before-subscribe"


async def test_int_overflow_raises_without_poisoning_pooled_connection(dorm_db: TestDB) -> None:
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1)
    try:
        assert await pool.scalar(pgd.select_expr(pgd.lit(1))) == 1
        snap_before = pool.stats()

        with pytest.raises(OverflowError):
            await pool.all(pgd.select(Region).where(Region.region_id == (1 << 63)))

        # Client-side validation failed before sending to PostgreSQL: connection stays healthy.
        assert await pool.scalar(pgd.select_expr(pgd.lit(2))) == 2
        snap_after = pool.stats()
        assert snap_after.connections_opened == snap_before.connections_opened
        assert snap_after.connections_closed == snap_before.connections_closed
    finally:
        await pool.close()


async def test_tx_stream_early_break_restores_statement_timeout(dorm_db: TestDB) -> None:
    await dorm_db.insert([Region(code=f"TO-{i}", name=f"Timeout {i}") for i in range(6)])

    async with dorm_db.transaction() as tx:
        before = await tx.scalar(pgd.select_expr(pgd.func("current_setting", "statement_timeout")))
        async for batch in tx.stream(
            pgd.select(Region).order_by(Region.region_id.asc()).timeout(0.5),
            batch_size=2,
        ):
            assert len(batch) == 2
            break
        after = await tx.scalar(pgd.select_expr(pgd.func("current_setting", "statement_timeout")))
        assert after == before


async def test_partial_sti_projection_client_json_matches_server_json(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    await dorm_db.insert(
        CardPayment(
            booking_id=seed.bookings[0].booking_id,
            amount=Decimal("200.00"),
            card_last4="4242",
        )
    )

    q = pgd.select(Payment).columns(Payment.payment_id, Payment.payment_method_type_id)
    srv = json.loads(await dorm_db.json(q, mode=JsonMode.SERVER))
    cli = json.loads(await dorm_db.json(q, mode=JsonMode.CLIENT))
    assert cli == srv
    assert list(cli[0].keys()) == ["payment_id", "payment_method_type_id"]


@dataclass(frozen=True, kw_only=True, slots=True)
class _DeletedRegionDto:
    code: str


async def test_tx_shortcuts_batch_insert_optimistic_update_and_delete_into(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    dorm_id = seed.dormitories[0].dormitory_id
    note = await dorm_db.insert(FrontDeskNote(dormitory_id=dorm_id, message="v1"))

    async with dorm_db.transaction() as tx:
        assert await tx.insert([]) == []
        inserted = await tx.insert([Region(code="TXB-1", name="Batch 1")])
        assert len(inserted) == 1

        updated = await tx.update(note, pgd.Patch(FrontDeskNote, message="v2"))
        assert updated.message == "v2"
        with pytest.raises(pgd.errors.OptimisticLockError):
            await tx.update(note, pgd.Patch(FrontDeskNote, message="stale"))

        deleted = await tx.delete(inserted[0], into=_DeletedRegionDto)
        assert deleted == _DeletedRegionDto(code="TXB-1")
