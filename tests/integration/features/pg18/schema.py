from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col, Range


class ShopOrder(pg.Table):
    # PG 18 native `DEFAULT uuidv7()` (server-generated monotonic UUIDv7)
    shop_order_id: Col[UUID] = pg.pk(default=pg.uuidv7())
    # Client-generated RFC 9562 UUIDv7 in Rust (zero RTT dependency!)
    correlation_id: Col[UUID] = pg.col(default=pg.uuidv7(client_generated=True))
    subtotal: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()
    tax_rate: Col[Annotated[Decimal, pg.Numeric(precision=5, scale=4)]] = pg.col(
        default=Decimal("0.19")
    )
    # PG 18 VIRTUAL generated column (zero disk storage, computed on read, read-only!)
    total: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.generated(
        mode=pg.enums.GeneratedMode.VIRTUAL,
    )

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (
            pg.Generated(
                cls.total,
                pg.func("round", cls.subtotal * (Decimal(1) + cls.tax_rate), 2, returns=Decimal),
            ),
        )


class Reservation(pg.Table):
    room_id: Col[int] = pg.col()
    during: Col[Range[datetime]] = pg.col()
    guest: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.during),)
