from datetime import date, time

import pgdorm as pgd
from tests.test_support.dorm import Code, Country, Money


class StageDormitoryDeleteRows(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    """Session-scoped temp table for testing zero-catalog-churn ON COMMIT DELETE ROWS."""

    code: pgd.Col[Code]
    name: pgd.Col[str]
    city: pgd.Col[str]
    country: pgd.Col[Country]
    timezone: pgd.Col[str]
    check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
    check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
    city_tax: pgd.Col[Money]
    opened_on: pgd.Col[date]
