from datetime import datetime

import pgdorm as pg
from pgdorm import Col


class MetricEvent(
    pg.Table,
    name="metric_events",
    partition_by=pg.PartitionBy.range("occurred_at"),
):
    event_id: Col[int] = pg.pk(default=pg.identity())
    occurred_at: Col[datetime] = pg.pk()
    service: Col[str] = pg.col()
    latency_ms: Col[pg.Int4] = pg.col()
