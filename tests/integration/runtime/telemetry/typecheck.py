from typing import assert_type

import pgdorm as pg
from tests.integration.runtime.telemetry.schema import ServiceEvent


def _check_telemetry_types(pool: pg.Pool) -> None:
    stats = pool.stats()
    assert_type(stats, pg.PoolStats)
    assert_type(stats.prepared_hit_ratio, float)
    assert_type(stats.connections_open, int)

    compiled = pool.compile(pg.select(ServiceEvent).tag("telemetry.check"))
    assert_type(compiled.op_tag, str | None)

    hook: pg.TelemetryHook = pg.LoggingTelemetry(slow_query_ms=50.0)
    pool.set_telemetry(hook)
    pool.set_telemetry(None)
