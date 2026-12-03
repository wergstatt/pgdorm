from datetime import datetime

import pgdorm as pg
from pgdorm import Col


class MetricEvent(pg.Table):
    metric_event_id: Col[int] = pg.pk(default=pg.identity())
    occurred_at: Col[datetime] = pg.pk()
    service: Col[str] = pg.col()
    latency_ms: Col[pg.Int4] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.occurred_at),)
