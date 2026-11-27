from decimal import Decimal
from typing import assert_type

from tests.models.inheritance.schema import CardPayment, WirePayment


def verify_sti_types() -> None:
    c = CardPayment(amount=Decimal("10.00"), card_last4="4242")
    assert_type(c.card_last4, str)
    w = WirePayment(amount=Decimal("20.00"), iban="DE123")
    assert_type(w.iban, str)
