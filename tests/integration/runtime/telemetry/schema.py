import pgdorm as pg
from pgdorm import Col


class ServiceEvent(pg.Table, schema="public"):
    service_event_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    latency_ms: Col[int] = pg.col()
