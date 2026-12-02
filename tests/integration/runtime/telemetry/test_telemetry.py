import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.integration.runtime.telemetry.schema import ServiceEvent


class _RecordingHook:
    def __init__(self) -> None:
        self.events: list[pg.WireFlushInfo] = []

    def on_flush(self, event: pg.WireFlushInfo) -> None:
        self.events.append(event)


async def test_pool_stats_and_op_tag_counters(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(ServiceEvent)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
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
            pg.insert(ServiceEvent)
            .values(ServiceEvent(code="evt-1", latency_ms=12))
            .returning(ServiceEvent)
            .tag("telemetry.insert_event")
        )
        assert pool.compile(ins).op_tag == "telemetry.insert_event"
        await pool.one(ins)

        q = (
            pg.select(ServiceEvent)
            .where(ServiceEvent.code == "evt-1")
            .tag("telemetry.fetch_by_code")
        )
        # First call = prepared miss; second call = prepared hit.
        await pool.one(q)
        await pool.one(q)

        # Duplicate unique key increments errors_total.
        with pytest.raises(pg.UniqueViolationError):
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
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(ServiceEvent)

    hook1 = _RecordingHook()
    assert isinstance(hook1, pg.TelemetryHook)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
        telemetry=hook1,
    )
    try:
        ins = (
            pg.insert(ServiceEvent)
            .values(ServiceEvent(code="evt-hook", latency_ms=25))
            .returning(ServiceEvent)
            .tag("telemetry.hook_insert")
        )
        await pool.one(ins)
        with pytest.raises(pg.UniqueViolationError):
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
        q = (
            pg.select(ServiceEvent)
            .where(ServiceEvent.code == "evt-hook")
            .tag("telemetry.hook_select")
        )
        async with pool.trace() as tr:
            fetched = await pool.one(q)
        assert fetched.latency_ms == 25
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
