from typing import assert_type

import pgdorm as pg
from tests.integration.relations.composite.schema import Order, OrderItem


async def verify_composite_join_types(pool: pg.Pool) -> None:
    q_entities = pg.select(Order).join(OrderItem, require_using=True)
    assert_type(q_entities, pg.Select[Order])
    orders = await pool.all(q_entities)
    assert_type(orders, list[Order])

    q_cols = q_entities.columns(Order.order_id, OrderItem.sku)
    assert_type(q_cols, pg.Select[tuple[int, str]])
    rows = await pool.all(q_cols)
    assert_type(rows, list[tuple[int, str]])

    q_comp_disambig = pg.select(Order).join(
        OrderItem,
        via=(OrderItem.tenant_id, OrderItem.order_id),
        require_using=True,
    )
    assert_type(q_comp_disambig, pg.Select[Order])
