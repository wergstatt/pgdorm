from datetime import UTC, datetime
from typing import assert_type

from tests.integration.models.partitioning.schema import MetricEvent


def verify_partitioning_types() -> None:
    ev = MetricEvent(occurred_at=datetime.now(UTC), service="api", latency_ms=5)
    assert_type(ev.latency_ms, int)
