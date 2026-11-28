from decimal import Decimal
from typing import assert_type

import pgdorm as pg
from tests.integration.models.inheritance.schema import (
    CardPayment,
    Payment,
    PaymentKind,
    PaymentType,
    WirePayment,
)


def verify_sti_types() -> None:
    assert_type(PaymentType.payment_type_id, pg.Col[PaymentKind])
    assert_type(PaymentType.code, pg.Col[str])
    assert_type(Payment.payment_type_id, pg.Col[PaymentKind])

    c = CardPayment(amount=Decimal("10.00"), card_last4="4242")
    assert_type(c.payment_type_id, PaymentKind)
    assert_type(c.card_last4, str)

    w = WirePayment(amount=Decimal("20.00"), iban="DE123")
    assert_type(w.payment_type_id, PaymentKind)
    assert_type(w.iban, str)
