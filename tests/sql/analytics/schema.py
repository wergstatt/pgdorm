from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Employee(pg.Table):
    employee_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col()
    department: Col[str] = pg.col()
    manager_id: Col[int | None] = pg.col(default=None)

    __constraints__ = (
        pg.ForeignKey(
            local_refs=(manager_id,),
            ref_cols=(employee_id,),
            on_delete="set_null",
        ),
    )


class Sale(pg.Table):
    sale_id: Col[int] = pg.pk(default=pg.identity())
    employee_id: Col[int] = pg.fk(Employee.employee_id, on_delete="cascade")
    region: Col[str] = pg.col()
    channel: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    bonus: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)] | None] = pg.col(default=None)
    paid: Col[bool] = pg.col(default=True)
