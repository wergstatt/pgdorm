from typing import Any, assert_type

import pgdorm as pg
from tests.relations.composite.schema import Order, OrderItem
from tests.wire.schema import Account, Transfer


async def verify_join_types(pool: pg.Pool) -> None:
    q_entities = pg.select(Order).join(OrderItem, require_using=True)
    assert_type(q_entities, pg.Select[Order])
    orders = await pool.all(q_entities)
    assert_type(orders, list[Order])

    q_cols = q_entities.columns(Order.order_id, OrderItem.sku)
    assert_type(q_cols, pg.Select[tuple[Any, ...]])
    rows = await pool.all(q_cols)
    assert_type(rows, list[tuple[Any, ...]])

    q_disambig = pg.select(Transfer).join(Account, on=Transfer.from_account_id)
    assert_type(q_disambig, pg.Select[Transfer])
    q_comp_disambig = pg.select(Order).join(
        OrderItem,
        on=(OrderItem.tenant_id, OrderItem.order_id),
        require_using=True,
    )
    assert_type(q_comp_disambig, pg.Select[Order])
