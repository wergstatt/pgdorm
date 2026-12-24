from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from tests.test_support.dorm import Region


class _NoopTelemetryHook:
    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        _ = event


def _check_telemetry_types(pool: pgd.Pool) -> None:
    stats = pool.stats()
    assert_type(stats, pgt.PoolStats)
    assert_type(stats.prepared_hit_ratio, float)
    assert_type(stats.connections_open, int)

    compiled = pool.compile(pgd.select(Region).tag("telemetry.check"))
    assert_type(compiled.op_tag, str | None)

    hook: pgt.TelemetryHook = _NoopTelemetryHook()
    pool.set_telemetry(hook)
    pool.set_telemetry(None)
