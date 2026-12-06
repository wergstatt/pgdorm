from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.integration.staging.schema import Product, ProductStage


async def verify_staging_and_merge_types(pool: pg.Pool) -> None:
    stmt = (
        pg.merge(Product)
        .using(ProductStage)
        .on(Product.sku)
        .when_matched_update(name=ProductStage.name, price=ProductStage.price)
        .when_not_matched_insert(
            sku=ProductStage.sku,
            name=ProductStage.name,
            price=ProductStage.price,
        )
        .returning(pg.merge_action(), Product.sku, pg.old(Product.price), pg.new(Product.price))
    )
    assert_type(stmt, pgt.Returning[tuple[str, str, Decimal, Decimal]])

    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            ProductStage,
            [ProductStage(sku="A", name="Alpha", price=Decimal("1.00"))],
            index_on=(ProductStage.sku,),
            analyze=True,
        )
        h = pipe.add(stmt)
        assert_type(h, pgt.PipeHandle[tuple[str, str, Decimal, Decimal]])
