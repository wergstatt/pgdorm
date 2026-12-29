import asyncio

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import Region


class _RecordingHook:
    def __init__(self) -> None:
        self.events: list[pgt.WireFlushInfo] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        self.events.append(event)


async def test_pool_stats_and_op_tag_counters(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path="core",
        pool_mode=pg_info.pool_mode,
    )
    try:
        initial = pool.stats()
        assert initial.max_size == 2
        assert initial.connections_opened == 1
        assert initial.connections_idle == 1
        assert initial.connections_in_use == 0
        assert initial.queries_executed == 0
        assert initial.prepared_hit_ratio == 0.0

        ins = (
            pgd.insert(Region)
            .values(Region(code="EVT1", name="Event 1"))
            .returning(Region)
            .tag("telemetry.insert_event")
        )
        assert pool.compile(ins).op_tag == "telemetry.insert_event"
        await pool.one(ins)

        q = pgd.select(Region).where(Region.code == "EVT1").tag("telemetry.fetch_by_code")
        # First call = prepared miss; second call = prepared hit.
        await pool.one(q)
        await pool.one(q)

        # Duplicate unique key increments errors_total.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pool.execute(ins)

        stats = pool.stats()
        assert stats.rtts_total == 4
        expected_queries = 16 if pg_info.pool_mode == "transaction" else 4
        assert stats.queries_executed == expected_queries
        assert stats.prepared_hits >= 2
        assert stats.prepared_misses >= 1
        assert stats.errors_total == 1
        assert 0.0 < stats.prepared_hit_ratio < 1.0
        assert stats.connections_idle == 1
        assert stats.connections_in_use == 0
        assert stats.connections_open == 1
    finally:
        await pool.close()


async def test_telemetry_hook_connect_swap_and_detach(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    hook1 = _RecordingHook()
    assert isinstance(hook1, pgt.TelemetryHook)

    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path="core",
        pool_mode=pg_info.pool_mode,
        telemetry=hook1,
    )
    try:
        ins = (
            pgd.insert(Region)
            .values(Region(code="EVTH", name="Event Hook"))
            .returning(Region)
            .tag("telemetry.hook_insert")
        )
        await pool.one(ins)
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pool.execute(ins)

        assert len(hook1.events) == 2
        ok_ev, err_ev = hook1.events
        assert ok_ev.sync_count == 1
        assert ok_ev.error_sqlstate is None
        assert [s.op_tag for s in ok_ev.statements if s.op_tag is not None] == [
            "telemetry.hook_insert"
        ]
        assert err_ev.error_sqlstate == "23505"
        assert err_ev.error_message is not None

        hook2 = _RecordingHook()
        pool.set_telemetry(hook2)
        q = pgd.select(Region).where(Region.code == "EVTH").tag("telemetry.hook_select")
        async with pool.trace() as tr:
            fetched = await pool.one(q)
        assert fetched.name == "Event Hook"
        assert tr.rtts == 1
        assert [s.op_tag for s in tr.statements if s.op_tag is not None] == [
            "telemetry.hook_select"
        ]
        assert len(hook1.events) == 2
        assert len(hook2.events) == 1
        tagged = [s for s in hook2.events[0].statements if s.op_tag is not None]
        assert [s.op_tag for s in tagged] == ["telemetry.hook_select"]
        assert "/* op:telemetry.hook_select */" in tagged[0].sql

        # Detach telemetry (zero-overhead default)
        pool.set_telemetry(None)
        await pool.one(q)
        assert len(hook2.events) == 1
    finally:
        await pool.close()


async def test_concurrent_and_nested_pool_trace_isolation(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=8,
        search_path="core",
        pool_mode=pg_info.pool_mode,
    )
    other_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path="core",
        pool_mode=pg_info.pool_mode,
    )
    try:
        # 1. 20 concurrent asyncio.gather tasks each see exactly their own 1 RTT and op_tag
        async def _traced_worker(idx: int) -> None:
            tag = f"trace.worker_{idx}"
            async with pool.trace() as tr:
                val = await pool.scalar(pgd.select_expr(pgd.lit(idx)).tag(tag))
            assert val == idx
            assert tr.rtts == 1
            tags = [s.op_tag for s in tr.statements if s.op_tag is not None]
            assert tags == [tag]

        await asyncio.gather(*(_traced_worker(i) for i in range(20)))

        # 2. Nested pool.trace() records inner flushes in both outer and inner traces
        async with pool.trace() as outer:
            assert await pool.scalar(pgd.select_expr(pgd.lit(1)).tag("trace.outer_before")) == 1
            async with pool.trace() as inner:
                assert await pool.scalar(pgd.select_expr(pgd.lit(2)).tag("trace.inner_only")) == 2
            assert await pool.scalar(pgd.select_expr(pgd.lit(3)).tag("trace.outer_after")) == 3
        assert inner.rtts == 1
        assert [s.op_tag for s in inner.statements if s.op_tag is not None] == ["trace.inner_only"]
        assert outer.rtts == 3
        assert [s.op_tag for s in outer.statements if s.op_tag is not None] == [
            "trace.outer_before",
            "trace.inner_only",
            "trace.outer_after",
        ]

        # 3. Pool isolation: other_pool is excluded, while pool.read_only() shares pool's trace
        ro = pool.read_only()
        async with pool.trace() as tr_pool:
            assert await ro.scalar(pgd.select_expr(pgd.lit(10)).tag("trace.ro_view")) == 10
            assert (
                await other_pool.scalar(pgd.select_expr(pgd.lit(20)).tag("trace.other_pool")) == 20
            )
        assert tr_pool.rtts == 1
        assert [s.op_tag for s in tr_pool.statements if s.op_tag is not None] == ["trace.ro_view"]

        # 4. pool.trace() opened inside an already-active transaction captures only inner flushes
        async with pool.transaction() as tx:
            await tx.scalar(pgd.select_expr(pgd.lit(100)).tag("trace.tx_outside"))
            async with pool.trace() as tr_in_tx:
                await tx.scalar(pgd.select_expr(pgd.lit(101)).tag("trace.tx_inside"))
            await tx.scalar(pgd.select_expr(pgd.lit(102)).tag("trace.tx_after"))
        assert tr_in_tx.rtts == 1
        assert [s.op_tag for s in tr_in_tx.statements if s.op_tag is not None] == [
            "trace.tx_inside"
        ]
    finally:
        await other_pool.close()
        await pool.close()


async def test_failing_telemetry_hook_does_not_abort_writes_or_transactions(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _FailingHook:
        def __init__(self, label: str) -> None:
            self.label = label
            self.calls = 0

        def on_flush(self, event: pgt.WireFlushInfo) -> None:
            _ = event
            self.calls += 1
            raise RuntimeError(f"exporter down ({self.label})")

    hook1 = _FailingHook("first")
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path="core",
        pool_mode=pg_info.pool_mode,
        telemetry=hook1,
    )
    try:
        with caplog.at_level("ERROR", logger="pgdorm.runtime._primitives._engine"):
            # 1. insert()
            inserted = await pool.insert(Region(code="THK1", name="Hook Insert"))
            assert inserted.code == "THK1"

            # 2. execute()
            affected = await pool.execute(
                pgd.insert(Region).values(Region(code="THK2", name="Hook Execute"))
            )
            assert affected == 1

            # 3. pipeline()
            async with pool.pipeline() as pipe:
                h_ins = pipe.insert(Region(code="THK3", name="Hook Pipeline"))
                h_cnt = pipe.scalar(
                    pgd.select(Region)
                    .columns(pgd.fn.count())
                    .where(Region.code.in_any(["THK1", "THK2", "THK3"]))
                )
            assert h_ins.one().code == "THK3"
            assert h_cnt.scalar() == 3

            # 4. copy_in()
            copied = await pool.copy_in(
                Region,
                [Region(code="THK4", name="Hook Copy")],
            )
            assert copied == 1

            # 5. stream()
            streamed_codes: list[str] = []
            async for batch in pool.stream(
                pgd.select(Region).where(Region.code.like("THK%")).order_by(Region.code),
                batch_size=2,
            ):
                streamed_codes.extend(r.code for r in batch)
            assert streamed_codes == ["THK1", "THK2", "THK3", "THK4"]

            # 6. transaction() with on_commit callback
            committed_events: list[str] = []
            async with pool.transaction() as tx:
                row = await tx.insert(Region(code="THK5", name="Hook Tx"))
                assert row.code == "THK5"
                tx.on_commit(lambda: committed_events.append("committed"))
            assert committed_events == ["committed"]

            assert hook1.calls >= 6
            # Logged exactly once for hook1 despite multiple flushes failing
            hook1_records = [
                r for r in caplog.records if "exporter down (first)" in str(r.exc_info)
            ]
            assert len(hook1_records) == 1

            # Swapping to a new failing hook logs once for the new hook
            hook2 = _FailingHook("second")
            pool.set_telemetry(hook2)
            assert (
                await pool.scalar(
                    pgd.select(Region).columns(pgd.fn.count()).where(Region.code == "THK5")
                )
                == 1
            )
            assert (
                await pool.scalar(
                    pgd.select(Region).columns(pgd.fn.count()).where(Region.code == "THK5")
                )
                == 1
            )
            assert hook2.calls == 2
            hook2_records = [
                r for r in caplog.records if "exporter down (second)" in str(r.exc_info)
            ]
            assert len(hook2_records) == 1
    finally:
        await pool.close()
