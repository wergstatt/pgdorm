from typing import assert_type

import pgdorm as pg
from tests.integration.relations.composite.schema import ShopOrder, ShopOrderItem


async def verify_composite_join_types(pool: pg.Pool) -> None:
    q_entities = pg.select(ShopOrder).join(ShopOrderItem, require_using=True)
    assert_type(q_entities, pg.Select[ShopOrder])
    orders = await pool.all(q_entities)
    assert_type(orders, list[ShopOrder])

    q_cols = q_entities.columns(ShopOrder.shop_order_id, ShopOrderItem.sku)
    assert_type(q_cols, pg.Select[tuple[int, str]])
    rows = await pool.all(q_cols)
    assert_type(rows, list[tuple[int, str]])

    q_comp_disambig = pg.select(ShopOrder).join(
        ShopOrderItem,
        via=(ShopOrderItem.tenant_id, ShopOrderItem.shop_order_id),
        require_using=True,
    )
    assert_type(q_comp_disambig, pg.Select[ShopOrder])
