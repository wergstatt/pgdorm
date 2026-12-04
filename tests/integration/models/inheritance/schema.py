from decimal import Decimal
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class PaymentType(pg.TypeTable):
    CARD = 1
    WIRE = 2


PaymentKind = PaymentType


class Payment(pg.Table):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_type_id: Col[PaymentType] = pg.discriminator(PaymentType)
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class CardPayment(Payment, variant=PaymentType.CARD):
    card_last4: Col[str] = pg.col()


class WirePayment(Payment, variant=PaymentType.WIRE):
    iban: Col[str] = pg.col()
