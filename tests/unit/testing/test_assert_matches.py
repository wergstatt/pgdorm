"""Unit tests for `pgdorm.testing.assert_matches()` and composable matchers."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import NamedTuple, assert_type
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.testing import (
    Matcher,
    any_of,
    anything,
    assert_matches,
    contains,
    each,
    ge,
    gt,
    has_length,
    instance_of,
    is_,
    le,
    lt,
    matching,
    ne,
    not_none,
    unordered,
)
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingStatusType,
    CardPayment,
    Guest,
    LoyaltyTierType,
    Room,
    RoomCategoryType,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True)
class _PaymentLine:
    amount: Decimal
    currency: str = "EUR"


class _StayCard(BaseModel):
    guest_name: str
    loyalty: LoyaltyTierType
    payments: list[_PaymentLine]


class _GuestMiniNT(NamedTuple):
    guest_id: int
    email: str


@dataclass(frozen=True, slots=True)
class _DiffRecord:
    actual: str
    expected: str


class _EvenCallable:
    def __call__(self, value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value % 2 == 0


def _is_positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_even_int(value: int) -> bool:
    return value % 2 == 0


def test_assert_matches_slotted_tables_dtos_dataclasses_namedtuples_and_sequences() -> None:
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
    ret_guest = assert_matches(
        guest, {"first_name": "Kofi", "loyalty_tier_type_id": LoyaltyTierType.GOLD}
    )
    assert ret_guest is guest
    assert_type(ret_guest, Guest)

    assert_matches(room, {"number": "101", "amenities": ["mud_spa", "ramp"]})

    # Keyword-argument field mode returns the original typed object unchanged.
    kw_guest = assert_matches(guest, email="kofi@dorm.test", peanut_points=120)
    assert kw_guest is guest
    assert_type(kw_guest, Guest)

    # Positional-only `actual`/`expected` lets models with those field names match via kwargs.
    diff_rec = _DiffRecord(actual="got", expected="want")
    assert_matches(diff_rec, actual="got", expected="want")

    # NamedTuple records support both attribute/mapping matching and positional matching.
    mini = _GuestMiniNT(guest_id=7, email="kofi@dorm.test")
    assert_matches(mini, guest_id=7, email="kofi@dorm.test")
    assert_matches(mini, (7, "kofi@dorm.test"))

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
    assert_matches(None, None)
    assert_matches(guest, phone=None)
    assert_matches(frozendict({"a": 1, "b": 2}), frozendict({"a": 1}))


def test_assert_matches_error_paths_none_sentinel_and_guardrails() -> None:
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

    # Multiple mismatches reported together, including missing attrs/keys, bool vs int, None, set.
    with pytest.raises(AssertionError) as exc_info:
        assert_matches(
            {
                "flag": True,
                "nested": {"a": 1},
                "items": [1, 2],
                "not_seq": 42,
                "scalar": "hi",
                "tags": {"x"},
                "nullable": 0,
            },
            {
                "flag": 1,
                "missing_k": "x",
                "missing_m": ge(1),
                "nested": {"missing_inner": 2},
                "items": [1],
                "not_seq": [1],
                "scalar": {"k": "v"},
                "tags": {"k": "v"},
                "nullable": None,
            },
        )
    msg = str(exc_info.value)
    assert "flag: expected 1, got True" in msg
    assert "missing_k: missing attribute or key (expected 'x')" in msg
    assert "missing_m: missing attribute or key (expected >= 1)" in msg
    assert "nested.missing_inner: missing attribute or key" in msg
    assert "items: expected length 1, got 2" in msg
    assert "not_seq: expected sequence, got int (42)" in msg
    assert "scalar: expected mapping or record object, got str ('hi')" in msg
    assert "tags: expected mapping or record object, got set ({'x'})" in msg
    assert "nullable: expected None, got 0" in msg

    guest = Guest(email="a@b.test", first_name="A", last_name="B")
    with pytest.raises(AssertionError, match="no_such_col: missing attribute or key"):
        assert_matches(guest, {"no_such_col": 1})
    with pytest.raises(AssertionError, match="<root>: expected 1, got 2"):
        assert_matches(2, 1)
    with pytest.raises(AssertionError, match="<root>: expected None, got 0"):
        assert_matches(0, None)
    with pytest.raises(AssertionError, match="<root>: expected mapping or record object"):
        assert_matches([1, 2], {"a": 1})
    with pytest.raises(TypeError, match="mapping keys must be str"):
        assert_matches({"a": 1}, {1: "a"})
    with pytest.raises(TypeError, match="requires an `expected` argument or keyword fields"):
        assert_matches(guest)
    with pytest.raises(TypeError, match="either positional `expected` or kwargs, not both"):
        assert_matches(guest, {"first_name": "A"}, last_name="B")  # ty: ignore[no-matching-overload]


def test_regex_predicates_and_type_equality() -> None:
    guest = Guest(email="Ada@Dorm.ORG", first_name="Ada", last_name="Lovelace", peanut_points=42)
    assert_matches(
        guest,
        email=re.compile(r"@dorm\.org$", re.IGNORECASE),
        peanut_points=_is_positive,
        first_name=lambda v: isinstance(v, str) and len(v) == 3,
    )
    assert_matches(b"pgdorm-v3", re.compile(rb"^pgdorm-v\d+$"))
    assert_matches(4, _EvenCallable())

    # Types and Enum classes are compared by equality, never invoked as predicates.
    assert_matches(ValueError, ValueError)
    assert_matches(LoyaltyTierType, LoyaltyTierType)
    with pytest.raises(AssertionError, match="expected <class 'ValueError'>"):
        assert_matches(KeyError, ValueError)

    # Regex mismatch and type-mismatch branches for both str and bytes patterns.
    with pytest.raises(
        AssertionError, match=re.escape(r"expected str matching regex '@dorm\\.org$'")
    ):
        assert_matches("ada@other.io", re.compile(r"@dorm\.org$"))
    with pytest.raises(AssertionError, match=r"expected str matching regex 'abc', got int \(42\)"):
        assert_matches(42, re.compile("abc"))
    with pytest.raises(AssertionError, match=r"expected bytes matching regex b'xyz', got b'abc'"):
        assert_matches(b"abc", re.compile(b"xyz"))
    with pytest.raises(
        AssertionError, match=r"expected bytes matching regex b'xyz', got str \('xyz'\)"
    ):
        assert_matches("xyz", re.compile(b"xyz"))

    # Predicate failure labels (named, lambda, callable without __name__, custom matching label,
    # and TypeError caught cleanly as a mismatch).
    with pytest.raises(AssertionError, match="expected predicate _is_positive, got -1"):
        assert_matches(-1, _is_positive)
    with pytest.raises(AssertionError, match="expected predicate, got 3"):
        assert_matches(3, _EvenCallable())
    with pytest.raises(AssertionError, match=r"expected predicate, got None \(raised TypeError:"):
        assert_matches(None, lambda v: v > 0)

    even_m = matching(_EvenCallable(), label="even int")
    assert repr(even_m) == "even int"
    assert_matches(8, even_m)
    with pytest.raises(AssertionError, match="expected even int, got 5"):
        assert_matches(5, even_m)

    named_m = matching(_is_positive)
    assert repr(named_m) == "predicate _is_positive"
    assert_matches(3, named_m)
    assert_matches(4, matching(_is_even_int, label="even"))
    assert_matches(4, _is_even_int)

    with pytest.raises(TypeError, match="requires a callable predicate"):
        matching(int)
    with pytest.raises(TypeError, match="requires a callable predicate"):
        matching("not_callable")  # ty: ignore[invalid-argument-type]


def test_anything_not_none_any_of_and_combinators() -> None:
    assert_matches([None, 1, "x"], [anything(), not_none(), anything()])
    assert repr(anything()) == "anything()"
    assert repr(not_none()) == "not_none()"
    with pytest.raises(AssertionError, match="x: expected not None, got None"):
        assert_matches({"x": None}, x=not_none())

    # any_of composes literals, Matchers, regexes, predicates (including TypeError-safe fallback).
    choice = any_of(None, gt(10), re.compile(r"^VIP-"), _is_positive, lambda v: v == "ok")
    assert_matches(None, choice)
    assert_matches(25, choice)
    assert_matches("VIP-1", choice)
    assert_matches("ok", choice)
    with pytest.raises(
        AssertionError,
        match=r"expected any_of\(None, > 10, re\.compile\('\^VIP-'\), predicate _is_positive, "
        r"predicate\), got 'nope'",
    ):
        assert_matches("nope", choice)

    with pytest.raises(ValueError, match="at least one option"):
        any_of()

    # & short-circuits when the left matcher fails; | delegates to any_of.
    bounded = ge(1) & le(4)
    assert isinstance(bounded, Matcher)
    assert repr(bounded) == "(>= 1 & <= 4)"
    assert_matches(1, bounded)
    assert_matches(4, bounded)
    with pytest.raises(AssertionError, match="<root>: expected >= 1, got 0"):
        assert_matches(0, bounded)
    with pytest.raises(AssertionError, match="<root>: expected <= 4, got 5"):
        assert_matches(5, bounded)

    guarded = instance_of(str) & matching(lambda s: s.startswith("ok"), label="starts with ok")
    with pytest.raises(AssertionError, match=r"expected instance of str, got NoneType \(None\)"):
        assert_matches(None, guarded)

    either = gt(10) | None
    assert_matches(None, either)
    assert_matches(12, either)
    with pytest.raises(AssertionError, match=r"expected any_of\(> 10, None\), got 3"):
        assert_matches(3, either)


def test_instance_of_matcher_types_unions_tuples_and_nested_fields() -> None:
    uid = uuid4()
    now = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    line = _PaymentLine(amount=Decimal("420.50"))
    row = {"uid": uid, "ts": now, "line": line, "items": (line,), "num": Decimal("3.5")}

    assert_matches(
        row,
        uid=instance_of(UUID, version=4),
        ts=instance_of(datetime),
        line=instance_of(_PaymentLine, amount=Decimal("420.50")),
        items=instance_of(tuple, [{"currency": "EUR"}]),
        num=instance_of(int | Decimal),
    )
    # Dormitory STI subclasses + Range attributes work seamlessly with instance_of + nested dicts.
    bank = BankTransfer(booking_id=1, amount=Decimal("420.50"), iban="PT50000201231234567890154")
    card = CardPayment(booking_id=1, amount=Decimal("99.00"), card_last4="4242")
    booking = Booking(
        dormitory_id=1,
        primary_guest_id=1,
        stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
        reference_code="DORM-01",
    )
    assert_matches(
        {"payments": [bank, card], "booking": booking},
        payments=unordered(
            [
                instance_of(
                    CardPayment, amount=Decimal("99.00"), card_last4=re.compile(r"^\d{4}$")
                ),
                instance_of(BankTransfer, amount=gt(100)),
            ]
        ),
        booking={"reference_code": "DORM-01", "stay": {"lower": date(2026, 7, 1), "empty": False}},
    )

    assert_matches(42, instance_of((int | Decimal, str), ge(40)))
    assert_matches(None, instance_of(type(None), None))
    assert repr(instance_of(datetime)) == "instance_of(datetime)"
    assert (
        repr(instance_of(_PaymentLine, amount=Decimal(10)))
        == "instance_of(_PaymentLine, amount=Decimal('10'))"
    )
    assert repr(instance_of(tuple, [1])) == "instance_of(tuple, [1])"

    with pytest.raises(
        AssertionError, match=r"line: expected instance of _PaymentLine, got str \('nope'\)"
    ):
        assert_matches({"line": "nope"}, line=instance_of(_PaymentLine, amount=Decimal(1)))
    with pytest.raises(
        AssertionError, match=r"line\.amount: expected Decimal\('99'\), got Decimal\('420\.50'\)"
    ):
        assert_matches({"line": line}, line=instance_of(_PaymentLine, amount=Decimal(99)))
    with pytest.raises(AssertionError, match=r"expected instance of int \| Decimal, got str"):
        assert_matches("bad", instance_of(int | Decimal))
    with pytest.raises(AssertionError, match=r"expected instance of int \| str, got float"):
        assert_matches(1.5, instance_of((int, str)))

    with pytest.raises(TypeError, match="either positional `expected` or kwargs, not both"):
        instance_of(int, 1, a=2)  # ty: ignore[no-matching-overload]
    for bad_spec in ("not_a_type", (), (int, "bad"), int | list[int]):
        with pytest.raises(TypeError, match="requires a type, union of types, or non-empty tuple"):
            instance_of(bad_spec)  # ty: ignore[invalid-argument-type]


def test_unordered_each_has_length_and_comparisons() -> None:
    # Unordered: exact 1-to-1 bijection (including non-greedy + multi-step augmenting path + sets).
    assert_matches([], unordered([]))
    assert_matches({"b", "a"}, unordered(["a", "b"]))
    assert_matches(
        [{"a": 1, "b": 2}, {"a": 1, "b": 99}],
        unordered([{"a": 1}, {"a": 1, "b": 2}]),
    )
    assert_matches([30, 20, 10], unordered([ge(10), ge(10), ge(30)]))
    assert repr(unordered([1, ge(2)])) == "unordered([1, >= 2])"

    # Unordered failure modes: bad type, wrong length, 1 unmatched item (path diff!), >1 unmatched.
    with pytest.raises(AssertionError, match=r"expected sequence or set, got str \('ab'\)"):
        assert_matches("ab", unordered(["a", "b"]))
    with pytest.raises(AssertionError, match=r"expected 2 item\(s\) \(unordered\), got 1"):
        assert_matches([1], unordered([1, 2]))
    with pytest.raises(AssertionError, match=r"rows\[1\]\.points: expected 20, got 99"):
        assert_matches(
            {"rows": [{"email": "a@x", "points": 10}, {"email": "b@x", "points": 99}]},
            rows=unordered([{"email": "b@x", "points": 20}, {"email": "a@x", "points": 10}]),
        )
    with pytest.raises(AssertionError, match=r"unordered mismatch — unmatched expected"):
        assert_matches([30, 10, 5], unordered([ge(30), ge(30), ge(30)]))
    with pytest.raises(TypeError, match="expects a sequence of expected items"):
        unordered("abc")

    # each(): positional, kwargs, sets, empty, errors, and guardrails.
    assert_matches([], each(gt(0)))
    assert_matches({2, 4, 6}, each(ge(2)))
    assert_matches(
        [_PaymentLine(amount=Decimal(10)), _PaymentLine(amount=Decimal(20))],
        each(currency="EUR", amount=gt(0)),
    )
    assert repr(each(currency="EUR")) == "each(currency='EUR')"
    with pytest.raises(AssertionError, match=r"\[1\]\.currency: expected 'EUR', got 'USD'"):
        assert_matches(
            [
                _PaymentLine(amount=Decimal(10)),
                _PaymentLine(amount=Decimal(20), currency="USD"),
            ],
            each(currency="EUR"),
        )
    with pytest.raises(AssertionError, match=r"expected sequence or set, got int \(7\)"):
        assert_matches(7, each(gt(0)))
    with pytest.raises(TypeError, match="requires an `expected` argument or keyword fields"):
        each()
    with pytest.raises(TypeError, match="either positional `expected` or kwargs, not both"):
        each(1, a=2)  # ty: ignore[no-matching-overload]

    # has_length(): exact int, nested Matcher, non-Sized, and guardrails.
    assert_matches([1, 2], has_length(2))
    assert_matches("abcd", has_length(ge(2) & le(5)))
    assert repr(has_length(ge(1))) == "has_length(>= 1)"
    with pytest.raises(AssertionError, match="items: expected length 3, got 2"):
        assert_matches({"items": [1, 2]}, items=has_length(3))
    with pytest.raises(AssertionError, match="len\\(items\\): expected <= 2, got 3"):
        assert_matches({"items": [1, 2, 3]}, items=has_length(le(2)))
    with pytest.raises(AssertionError, match=r"expected sized object \(has_length\(2\)\), got int"):
        assert_matches(42, has_length(2))
    with pytest.raises(TypeError, match="non-negative int or a Matcher"):
        has_length(True)
    with pytest.raises(TypeError, match="non-negative int or a Matcher"):
        has_length("2")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="length must be >= 0"):
        has_length(-1)

    # Ordering matchers: gt, ge, lt, le across numeric/datetime, bool guard, incompatible types.
    t1 = datetime(2026, 7, 1, tzinfo=UTC)
    t2 = datetime(2026, 7, 2, tzinfo=UTC)
    assert_matches(
        {"a": Decimal("5.5"), "b": 5, "c": t1, "d": 10, "flag": True},
        a=gt(5),
        b=ge(5),
        c=lt(t2),
        d=le(10),
        flag=gt(False),
    )
    with pytest.raises(AssertionError, match="expected > 5, got 5"):
        assert_matches(5, gt(5))
    with pytest.raises(AssertionError, match="expected < 5, got 5"):
        assert_matches(5, lt(5))
    with pytest.raises(AssertionError, match="expected >= 1, got True"):
        assert_matches(True, ge(1))
    with pytest.raises(AssertionError, match="expected > 0, got None"):
        assert_matches(None, gt(0))


def test_invert_ne_contains_and_is_matchers() -> None:
    # Matcher.__invert__ (~m) negates any matcher cleanly and composes with & / |.
    no_secret = ~contains("secret")
    assert repr(no_secret) == "not (contains('secret'))"
    assert_matches("public payload", no_secret)
    assert_matches(
        '{"iban":"<redacted>"}',
        ~contains("PT50000201231234567890154") & contains('"iban":"<redacted>"'),
    )
    with pytest.raises(
        AssertionError, match=r"<root>: expected not \(contains\('secret'\)\), got 'my secret'"
    ):
        assert_matches("my secret", no_secret)

    not_ab = ~any_of("a", "b")
    assert_matches("c", not_ab)
    with pytest.raises(
        AssertionError, match=r"<root>: expected not \(any_of\('a', 'b'\)\), got 'a'"
    ):
        assert_matches("a", not_ab)

    # ne(): strict bool/int semantics matching assert_matches, plus None handling.
    assert repr(ne(5)) == "!= 5"
    assert_matches(6, ne(5))
    assert_matches(True, ne(1))
    assert_matches(1, ne(True))
    assert_matches(0, ne(None))
    with pytest.raises(AssertionError, match="<root>: expected != 5, got 5"):
        assert_matches(5, ne(5))
    with pytest.raises(AssertionError, match="<root>: expected != True, got True"):
        assert_matches(True, ne(True))
    with pytest.raises(AssertionError, match="<root>: expected != None, got None"):
        assert_matches(None, ne(None))

    # contains(): substrings (str/bytes), sequences, sets, mappings, and nested Matchers.
    bank = BankTransfer(booking_id=1, amount=Decimal("420.50"), iban="PT50000201231234567890154")
    card = CardPayment(booking_id=1, amount=Decimal("99.00"), card_last4="4242")
    assert_matches("direct PostgreSQL backend verified", contains("direct PostgreSQL"))
    assert_matches(b"raw payload", contains(b"raw"))
    assert_matches(["a", "b"], contains("a"))
    assert_matches(("a", "b"), contains("b"))
    assert_matches({"a", "b"}, contains("b"))
    assert_matches({"k": 1}, contains("k"))
    assert_matches(frozendict({"k": 1}), contains("k"))
    assert_matches([card, bank], contains(instance_of(BankTransfer, amount=gt(100))))
    assert_matches({1, 5, 15}, contains(gt(10)))
    assert repr(contains("ok")) == "contains('ok')"
    assert repr(contains(gt(10))) == "contains(> 10)"

    with pytest.raises(AssertionError, match=r"expected contains\('missing'\), got 'hello'"):
        assert_matches("hello", contains("missing"))
    with pytest.raises(AssertionError, match=r"expected contains\(123\), got 'hello'"):
        assert_matches("hello", contains(123))
    with pytest.raises(AssertionError, match=r"expected contains\('x'\), got 42"):
        assert_matches(42, contains("x"))
    with pytest.raises(AssertionError, match=r"expected contains\(> 10\), got \[1, 2\]"):
        assert_matches([1, 2], contains(gt(10)))
    with pytest.raises(AssertionError, match=r"expected contains\(> 10\), got 42"):
        assert_matches(42, contains(gt(10)))

    # is_(): strict object identity (distinguishes TypeTable IntEnum singletons from plain int).
    status_m = is_(BookingStatusType.CONFIRMED)
    assert repr(status_m) == f"is {BookingStatusType.CONFIRMED!r}"
    assert_matches({"status": BookingStatusType.CONFIRMED}, status=status_m)
    assert_matches(BookingStatusType.CONFIRMED, ~is_(BookingStatusType.CANCELLED))
    with pytest.raises(
        AssertionError,
        match=rf"status: expected is .*CONFIRMED.*, got {int(BookingStatusType.CONFIRMED)}",
    ):
        assert_matches({"status": int(BookingStatusType.CONFIRMED)}, status=status_m)
    sentinel_a = object()
    sentinel_b = object()
    assert_matches(sentinel_a, is_(sentinel_a))
    with pytest.raises(AssertionError, match="expected is <object object"):
        assert_matches(sentinel_b, is_(sentinel_a))
