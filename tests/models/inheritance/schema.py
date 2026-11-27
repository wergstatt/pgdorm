from decimal import Decimal
from enum import IntEnum
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class PaymentKind(IntEnum):
    CARD = 1
    WIRE = 2


class PaymentType(pg.TypeTable, enum=PaymentKind):
    payment_type_id: Col[PaymentKind] = pg.pk()


class Payment(pg.Table):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_type_id: Col[PaymentKind] = pg.discriminator(PaymentType.payment_type_id)
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class CardPayment(Payment, variant=PaymentKind.CARD):
    card_last4: Col[str] = pg.col()


class WirePayment(Payment, variant=PaymentKind.WIRE):
    iban: Col[str] = pg.col()
