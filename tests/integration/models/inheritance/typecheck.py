from decimal import Decimal
from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import BoundCol
from tests.test_support.dorm import (
    BankTransfer,
    CardPayment,
    Payment,
    PaymentMethod,
    PaymentMethodType,
)


def verify_sti_types() -> None:
    assert_type(PaymentMethodType.pk, pgd.Col[PaymentMethodType])
    assert_type(PaymentMethodType.code, pgd.Col[str])
    assert_type(PaymentMethodType.CARD.code, str)
    assert_type(PaymentMethodType.CARD.pk, PaymentMethodType)
    assert_type(pgd.select(PaymentMethodType), pgt.Select[PaymentMethodType])
    assert_type(Payment.payment_method_type_id, BoundCol[Payment, PaymentMethod])

    c = CardPayment(booking_id=1, amount=Decimal("10.00"), card_last4="4242")
    assert_type(c.payment_method_type_id, PaymentMethod)
    assert_type(c.card_last4, str)

    t = BankTransfer(booking_id=1, amount=Decimal("20.00"), iban="DE123")
    assert_type(t.payment_method_type_id, PaymentMethod)
    assert_type(t.iban, str)
