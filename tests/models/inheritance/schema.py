from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Payment(pg.Table, name="payments"):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    kind: Col[str] = pg.discriminator()
    amount: Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.col()


class CardPayment(Payment, variant="card"):
    card_last4: Col[str] = pg.col()


class WirePayment(Payment, variant="wire"):
    iban: Col[str] = pg.col()
