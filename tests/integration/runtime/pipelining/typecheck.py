from datetime import date
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.runtime import DualPool, ExplainOptions, RetryPolicy, TxOptions
from tests.test_support.dorm import Dormitory, RatePlan


async def verify_transaction_and_pipeline_types(pool: pg.Pool) -> None:
    ref = pg.currval(Dormitory.dormitory_id)
    assert_type(ref, int)

    async with pool.transaction(
        TxOptions(
            isolation=pg.enums.IsolationLevel.SERIALIZABLE,
            local_settings={"app.tenant_id": "DE"},
            max_savepoints=64,
        )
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

    result = await pool.retry_transaction(work, retry=RetryPolicy(max_attempts=3))
    assert_type(result, list[Dormitory])

    # tx.explain() & Pool/ReadPool/Scoped explain() typing
    app_role = pg.Role("app_reader")
    assert_type(
        await pool.explain(
            pg.select(Dormitory), ExplainOptions(local_settings={"app.x": "1"}, role=app_role)
        ),
        pgt.ExplainPlan,
    )
    scoped = pool.as_role(app_role)
    assert_type(await scoped.explain(pg.select(Dormitory)), pgt.ExplainPlan)
    assert_type(await scoped.read_only().explain(pg.select(Dormitory)), pgt.ExplainPlan)
    async with pool.transaction() as ex_tx:
        assert_type(await ex_tx.explain(pg.select(Dormitory)), pgt.ExplainPlan)
    async with pool.read_transaction() as ex_rtx:
        assert_type(await ex_rtx.explain(pg.select(Dormitory)), pgt.ExplainPlan)

    dual = DualPool(pool, pool)
    assert_type(dual.tx, pg.Pool)
    assert_type(dual.direct, pg.Pool)
    assert_type(await dual.all(pg.select(Dormitory)), list[Dormitory])

    # ReadTransaction.pipeline(commit=True) and scalars() typing across executors & PipeHandle
    ro = pool.read_only()
    q_ids = pg.select(Dormitory).columns(Dormitory.dormitory_id)
    q_codes = pg.select(Dormitory).columns(Dormitory.code)
    q_two = pg.select(Dormitory).columns(Dormitory.dormitory_id, Dormitory.code)
    ins_id = (
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="D2",
                name="Annex",
                city="Berlin",
                country="DE",
                timezone="Europe/Berlin",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )

    assert_type(await pool.scalars(q_ids), list[int])
    assert_type(await pool.scalars(ins_id), list[int])
    assert_type(await ro.scalars(q_codes), list[str])

    # Negative guardrails: ReadPool rejects writes; wide/entity queries fail statically
    await ro.scalars(ins_id)  # ty: ignore[invalid-argument-type]
    await pool.scalars(q_two)  # ty: ignore[invalid-argument-type]
    await pool.scalars(pg.select(Dormitory))  # ty: ignore[invalid-argument-type]

    async with pool.read_transaction(TxOptions(local_settings={"app.tenant_id": "DE"})) as rtx:
        assert_type(rtx, pgt.ReadTransaction)
        assert_type(await rtx.scalars(q_ids), list[int])
        await rtx.scalars(ins_id)  # ty: ignore[invalid-argument-type]
        async with rtx.pipeline(commit=True) as rpipe:
            assert_type(rpipe, pgt.ReadPipeline)
            h_ids = rpipe.add(q_ids)
            h_sc = rpipe.scalar(q_codes)
        assert_type(h_ids.scalars(), list[int])
        assert_type(h_sc.scalars(), list[str])
