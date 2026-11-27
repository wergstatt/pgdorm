from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Product(pg.Table):
    product_id: Col[int] = pg.pk(default=pg.identity())
    sku: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class ProductStage(pg.Table, name="stage_product", temp=True, on_commit="delete_rows"):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class ProductDropStage(pg.Table, name="stage_product_drop", temp=True, on_commit="drop"):
    sku: Col[str] = pg.col()
    name: Col[str] = pg.col()
    price: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
