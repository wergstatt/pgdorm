"""PostgreSQL 18 superpowers: uuidv7(), VIRTUAL generated columns, RETURNING OLD/NEW, & temporal."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
from pgdorm import Col, Range


class Order(pg.Table, name="orders"):
    # PG 18 native `DEFAULT uuidv7()` (server-generated monotonic UUIDv7)
    id: Col[UUID] = pg.pk(default=pg.uuidv7())
    # Client-generated RFC 9562 UUIDv7 in Rust (zero RTT dependency!)
    correlation_id: Col[UUID] = pg.col(default=pg.uuidv7(client_generated=True))
    subtotal: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.col()
    tax_rate: Col[Annotated[Decimal, pg.Numeric(5, 4)]] = pg.col(default=Decimal("0.19"))
    # PG 18 VIRTUAL generated column (zero disk storage, computed on read, read-only!)
    total: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.generated(
        'round("subtotal" * (1 + "tax_rate"), 2)',
        mode="virtual",
    )


class Reservation(pg.Table, name="reservations"):
    """PG 18 native temporal PRIMARY KEY (`WITHOUT OVERLAPS`) over `TSTZRANGE`."""

    room_id: Col[int] = pg.col()
    during: Col[Range[datetime]] = pg.col()
    guest: Col[str] = pg.col()

    __constraints__ = (pg.TemporalPrimaryKey(room_id, during),)
