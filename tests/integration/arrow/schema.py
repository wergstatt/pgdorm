from datetime import datetime
from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Metric(pg.Table, schema="public"):
    metric_id: Col[int] = pg.pk(default=pg.identity())
    service: Col[str] = pg.col()
    code: Col[pg.Int4] = pg.col()
    active: Col[bool] = pg.col(default=True)
    value: Col[float] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    note: Col[str | None] = pg.col(default=None)
    tags: Col[list[str]] = pg.col(default_factory=list)
    recorded_at: Col[datetime] = pg.col()


class StageMetric(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    service: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
