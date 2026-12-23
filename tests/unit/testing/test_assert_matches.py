"""Unit tests for `pgdorm.testing.assert_matches()`."""

from dataclasses import dataclass
from decimal import Decimal

import pytest
from pydantic import BaseModel

from pgdorm.testing import assert_matches
from tests.test_support.dorm import Guest, LoyaltyTierType, Room, RoomCategoryType

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True)
class _PaymentLine:
    amount: Decimal
    currency: str = "EUR"


class _StayCard(BaseModel):
    guest_name: str
    loyalty: LoyaltyTierType
    payments: list[_PaymentLine]


def test_assert_matches_slotted_tables_dtos_dataclasses_and_sequences() -> None:
    guest = Guest(
        email="kofi@dorm.test",
        first_name="Kofi",
        last_name="Dumbo",
        peanut_points=120,
        loyalty_tier_type_id=LoyaltyTierType.GOLD,
    )
    room = Room(
        dormitory_id=1,
        room_category_type_id=RoomCategoryType.PENTHOUSE,
        number="101",
        floor=1,
        max_weight_kg=6000,
        max_guests=2,
        amenities=["mud_spa", "ramp"],
    )
    assert_matches(guest, {"first_name": "Kofi", "loyalty_tier_type_id": LoyaltyTierType.GOLD})
    assert_matches(room, {"number": "101", "amenities": ["mud_spa", "ramp"]})

    card = _StayCard(
        guest_name="Kofi Dumbo",
        loyalty=LoyaltyTierType.GOLD,
        payments=[
            _PaymentLine(amount=Decimal("250.00")),
            _PaymentLine(amount=Decimal("50.00"), currency="USD"),
        ],
    )
    assert_matches(
        {"card": card, "guest": guest},
        {
            "card": {
                "guest_name": "Kofi Dumbo",
                "payments": [{"amount": Decimal("250.00")}, {"currency": "USD"}],
            },
            "guest": {"peanut_points": 120},
        },
    )
    assert_matches([guest, room], [{"first_name": "Kofi"}, {"floor": 1}])
    assert_matches("hello", "hello")
    assert_matches(b"raw", b"raw")


def test_assert_matches_error_paths_and_guardrails() -> None:
    card = _StayCard(
        guest_name="Kofi",
        loyalty=LoyaltyTierType.GOLD,
        payments=[
            _PaymentLine(amount=Decimal("250.00")),
            _PaymentLine(amount=Decimal("40.00")),
        ],
    )
    with pytest.raises(
        AssertionError,
        match=r"payments\[1\]\.amount: expected Decimal\('50\.00'\), got Decimal\('40\.00'\)",
    ):
        assert_matches(
            card,
            {"payments": [{"amount": Decimal("250.00")}, {"amount": Decimal("50.00")}]},
        )

    # Multiple mismatches reported together, including missing attrs/keys and bool vs int.
    with pytest.raises(AssertionError) as exc_info:
        assert_matches(
            {"flag": True, "nested": {"a": 1}, "items": [1, 2], "not_seq": 42, "scalar": "hi"},
            {
                "flag": 1,
                "missing_k": "x",
                "nested": {"missing_inner": 2},
                "items": [1],
                "not_seq": [1],
                "scalar": {"k": "v"},
            },
        )
    msg = str(exc_info.value)
    assert "flag: expected 1, got True" in msg
    assert "missing_k: missing attribute or key" in msg
    assert "nested.missing_inner: missing attribute or key" in msg
    assert "items: expected length 1, got 2" in msg
    assert "not_seq: expected sequence, got int (42)" in msg
    assert "scalar: expected mapping or record object, got str ('hi')" in msg

    # Missing attribute on a slotted pg.Table row and root scalar mismatch.
    guest = Guest(email="a@b.test", first_name="A", last_name="B")
    with pytest.raises(AssertionError, match="no_such_col: missing attribute or key"):
        assert_matches(guest, {"no_such_col": 1})
    with pytest.raises(AssertionError, match="<root>: expected 1, got 2"):
        assert_matches(2, 1)
    with pytest.raises(AssertionError, match="<root>: expected mapping or record object"):
        assert_matches([1, 2], {"a": 1})
    with pytest.raises(TypeError, match="mapping keys must be str"):
        assert_matches({"a": 1}, {1: "a"})
