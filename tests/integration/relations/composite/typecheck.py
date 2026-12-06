from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import RatePlan, StayQuote


async def verify_composite_join_types(pool: pg.Pool) -> None:
    q_entities = pg.select(RatePlan).join(StayQuote, require_using=True)
    assert_type(q_entities, pgt.Select[RatePlan])
    plans = await pool.all(q_entities)
    assert_type(plans, list[RatePlan])

    q_cols = q_entities.columns(RatePlan.rate_plan_id, StayQuote.nightly_price)
    assert_type(q_cols, pgt.Select[tuple[int, Decimal]])
    rows = await pool.all(q_cols)
    assert_type(rows, list[tuple[int, Decimal]])

    q_comp_disambig = pg.select(RatePlan).join(
        StayQuote,
        via=(StayQuote.dormitory_id, StayQuote.rate_plan_id),
        require_using=True,
    )
    assert_type(q_comp_disambig, pgt.Select[RatePlan])
