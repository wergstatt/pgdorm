from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Product(pg.Table, schema="public"):
    product_id: Col[int] = pg.pk(default=pg.identity())
    sku: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class StageProduct(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class StageProductDrop(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


ProductStage = StageProduct
ProductDropStage = StageProductDrop
