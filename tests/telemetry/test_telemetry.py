import logging
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.telemetry.schema import ServiceEvent


class _FakeSpan:
    def __init__(self, name: str, attributes: dict[str, Any]) -> None:
        self.name = name
        self.attributes = dict(attributes)
        self.ended = False

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def end(self) -> None:
        self.ended = True


class _FakeTracer:
    def __init__(self) -> None:
        self.spans: list[_FakeSpan] = []

    def start_span(self, name: str, *, attributes: dict[str, Any]) -> _FakeSpan:
        span = _FakeSpan(name, attributes)
        self.spans.append(span)
        return span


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
        assert stats.queries_executed == 4
        assert stats.prepared_hits >= 2
        assert stats.prepared_misses >= 1
        assert stats.errors_total == 1
        assert 0.0 < stats.prepared_hit_ratio < 1.0
        assert stats.connections_idle == 1
        assert stats.connections_in_use == 0
        assert stats.connections_open == 1
    finally:
        await pool.close()


async def test_logging_and_otel_telemetry_adapters(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    caplog: pytest.LogCaptureFixture,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(ServiceEvent)

    logger = logging.getLogger("pgdorm.test.telemetry")
    log_hook = pg.LoggingTelemetry(logger=logger, slow_query_ms=0.0, log_all=True)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
        telemetry=log_hook,
    )
    try:
        ins = (
            pg.insert(ServiceEvent)
            .values(ServiceEvent(code="evt-log", latency_ms=25))
            .returning(ServiceEvent)
            .tag("telemetry.log_insert")
        )
        with caplog.at_level(logging.DEBUG, logger="pgdorm.test.telemetry"):
            await pool.one(ins)
            with pytest.raises(pg.UniqueViolationError):
                await pool.execute(ins)

        assert len(caplog.records) == 2
        ok_rec, err_rec = caplog.records
        assert ok_rec.levelno == logging.WARNING
        assert getattr(ok_rec, "pgdorm_ops", None) == ("telemetry.log_insert",)

        # With high slow_query_ms and log_all=True, normal queries log at DEBUG
        log_hook.slow_query_ms = 60_000.0
        with caplog.at_level(logging.DEBUG, logger="pgdorm.test.telemetry"):
            await pool.all(pg.select(ServiceEvent).tag("telemetry.debug_all"))
        assert caplog.records[-1].levelno == logging.DEBUG

        # OtelTelemetry default adapter (minimal attrs + non-SQLSTATE error path)
        min_tracer = _FakeTracer()
        min_otel = pg.OtelTelemetry(min_tracer)
        min_otel.on_flush(
            pg.WireFlushInfo(
                wave_index=0,
                sync_count=1,
                bytes_sent=10,
                bytes_recv=10,
                wall_us=50,
                pool_wait_us=0,
                statements=(),
                error_sqlstate=None,
                error_message="connection closed",
            )
        )
        assert min_tracer.spans[-1].attributes["error.type"] == "pgdorm.error"
        assert getattr(ok_rec, "pgdorm_rtts", None) == 1
        assert getattr(ok_rec, "pgdorm_sqlstate", None) is None

        assert err_rec.levelno == logging.ERROR
        assert getattr(err_rec, "pgdorm_sqlstate", None) == "23505"
        assert getattr(err_rec, "pgdorm_ops", None) == ("telemetry.log_insert",)

        # Swap live telemetry hook to duck-typed OpenTelemetry adapter
        tracer = _FakeTracer()
        pool.set_telemetry(
            pg.OtelTelemetry(
                tracer=tracer,
                db_name=pg_info.database,
                server_address=pg_info.host,
                record_sql=True,
            )
        )
        q = (
            pg.select(ServiceEvent)
            .where(ServiceEvent.code == "evt-log")
            .tag("telemetry.otel_select")
        )
        async with pool.trace() as tr:
            fetched = await pool.one(q)
        assert fetched.latency_ms == 25
        assert tr.rtts == 1
        assert tr.statements[0].op_tag == "telemetry.otel_select"

        assert len(tracer.spans) == 1
        span = tracer.spans[0]
        assert span.ended is True
        assert span.name == "postgresql telemetry.otel_select"
        assert span.attributes["db.system.name"] == "postgresql"
        assert span.attributes["db.query.summary"] == "telemetry.otel_select"
        assert span.attributes["db.namespace"] == pg_info.database
        assert span.attributes["pgdorm.rtts"] == 1
        assert "/* op:telemetry.otel_select */" in span.attributes["db.query.text"]

        # Error span captures SQLSTATE cleanly
        with pytest.raises(pg.UniqueViolationError):
            await pool.execute(ins)
        assert len(tracer.spans) == 2
        err_span = tracer.spans[1]
        assert err_span.ended is True
        assert err_span.attributes["db.response.status_code"] == "23505"
        assert err_span.attributes["error.type"] == "23505"

        # Detach telemetry (zero-overhead default)
        pool.set_telemetry(None)
        await pool.one(q)
        assert len(tracer.spans) == 2
    finally:
        await pool.close()

    if pg_info.major_version == 18:
        q_plan = (
            pg.select(ServiceEvent)
            .where(ServiceEvent.code == "evt-log")
            .tag("telemetry.otel_select")
        )
        plan = await pg_db.explain(q_plan, disable_seqscan=True)
        plan.assert_no_seq_scan()
        readme_md, schema_svg = render_scenario_readme(
            title="Structured Telemetry, PoolStats & OpenTelemetry Spans",
            overview=(
                "Zero-cost-when-off observability built directly into the Rust wire layer: "
                "lock-free `PoolStats` counters (RTTs, prepared cache hit ratio, errors, "
                "connection counts), `TelemetryHook` protocol, stdlib `LoggingTelemetry` "
                "(slow-query & SQLSTATE error alerts), and duck-typed `OtelTelemetry` "
                "emitting PostgreSQL semantic-convention spans tagged with `/* op:... */`."
            ),
            tables=[ServiceEvent],
            records=[
                SpecRecord(
                    test_name="otel_select",
                    sql=plan.sql,
                    rtts=1,
                    plan_summary=plan.summary(),
                )
            ],
            test_file="test_telemetry.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
