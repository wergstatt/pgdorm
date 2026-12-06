from datetime import date
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import Dormitory, RatePlan


async def verify_transaction_and_pipeline_types(pool: pg.Pool) -> None:
    ref = pg.currval(Dormitory.dormitory_id)
    assert_type(ref, int)

    async with pool.transaction(
        isolation=pg.enums.IsolationLevel.SERIALIZABLE,
        local_settings={"app.tenant_id": "DE"},
        max_savepoints=64,
    ) as tx:
        assert_type(tx, pg.Transaction)

        async with tx.pipeline(commit=True) as pipe:
            h_dorm = pipe.add(
                pg.insert(Dormitory)
                .values(
                    Dormitory(
                        code="D1",
                        name="Main",
                        city="Berlin",
                        country="DE",
                        timezone="Europe/Berlin",
                        opened_on=date(2025, 1, 1),
                    )
                )
                .returning(Dormitory)
            )
            assert_type(h_dorm, pgt.PipeHandle[Dormitory])

            h_plan = pipe.add(
                pg.insert(RatePlan)
                .values(
                    RatePlan(
                        dormitory_id=pg.currval(Dormitory.dormitory_id),
                        name="init",
                    )
                )
                .returning(RatePlan)
            )
            assert_type(h_plan, pgt.PipeHandle[RatePlan])

        dorm = h_dorm.one()
        assert_type(dorm, Dormitory)
        plans = h_plan.all()
        assert_type(plans, list[RatePlan])

        async with tx.savepoint() as sp_name:
            assert_type(sp_name, str)

    async def work(tx: pg.Transaction) -> list[Dormitory]:
        return await tx.all(pg.select(Dormitory))

    result = await pool.retry_transaction(work, max_attempts=3)
    assert_type(result, list[Dormitory])
