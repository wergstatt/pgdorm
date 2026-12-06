from datetime import date, time

import pgdorm as pg
from tests.test_support.dorm import Code, Country, Money


class StageDormitoryDeleteRows(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    """Session-scoped temp table for testing zero-catalog-churn ON COMMIT DELETE ROWS."""

    code: pg.Col[Code]
    name: pg.Col[str]
    city: pg.Col[str]
    country: pg.Col[Country]
    timezone: pg.Col[str]
    check_in: pg.Col[time] = pg.col(default=time(15, 0))
    check_out: pg.Col[time] = pg.col(default=time(11, 0))
    city_tax: pg.Col[Money]
    opened_on: pg.Col[date]
