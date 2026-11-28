from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from tests.sql.analytics.schema import Employee, Sale


def _check_analytics_types() -> None:
    mgr = Employee.alias("mgr")
    assert_type(mgr, type[Employee])
    assert_type(mgr.name, pg.Col[str])

    rn = pg.row_number().over(partition_by=[Sale.region], order_by=[Sale.amount.desc()]).alias("rn")
    assert_type(rn, pg.Expr[int])

    q = (
        pg.select(Sale)
        .columns(Sale.region, pg.sum(Sale.amount), rn)
        .group_by(pg.rollup(Sale.region))
        .having(pg.count() >= 1)
        .qualify(rn <= 3)
        .for_update(skip_locked=True)
    )
    assert_type(q, pg.Select[tuple[str, Decimal | None, int]])

    ks = pg.tuple_(Sale.region, Sale.amount) > ("eu", Decimal("10.00"))
    assert_type(ks, pg.Expr[bool])
