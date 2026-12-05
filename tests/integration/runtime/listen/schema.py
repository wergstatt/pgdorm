import pgdorm as pg
from pgdorm import Col


class EventLog(pg.Table, schema="public"):
    event_log_id: Col[int] = pg.pk(default=pg.identity())
    channel: Col[str] = pg.col()
    payload: Col[str] = pg.col()
