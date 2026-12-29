"""Unit tests for STI INSERT...SELECT / MERGE discriminator injection and param LIMIT/OFFSET."""

from decimal import Decimal

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    CardPayment,
    Payment,
    Room,
)
from tests.test_support.model_fixtures import SoftDeleteCardPay, SoftDeleteNote


def test_sti_insert_from_select_injects_discriminator_and_rejects_mismatch() -> None:
    card_v = CardPayment.__pg_meta__.variant
    bank_v = BankTransfer.__pg_meta__.variant
    inh = CardPayment.__pg_meta__.inheritance
    assert inh is not None
    assert inh.discriminator_col is not None
    disc_col = inh.discriminator_col
    src = pgd.select(Booking).columns(
        Booking.booking_id,
        pgd.lit(Decimal("12.50")).alias("amount"),
        pgd.lit("1234").alias("card_last4"),
    )
    q = pgd.insert(CardPayment).from_select(
        src,
        columns=(CardPayment.booking_id, CardPayment.amount, CardPayment.card_last4),
    )
    c = pgd.compile(q)
    assert disc_col in c.sql
    assert "AS _pgd_src(_c0, _c1, _c2)" in c.sql
    assert card_v in c.params

    # Explicit matching literal discriminator is accepted without double injection
    src_match = pgd.select(Booking).columns(
        Booking.booking_id,
        pgd.lit(Decimal("12.50")).alias("amount"),
        pgd.lit(card_v).alias(disc_col),
    )
    q_match = pgd.insert(CardPayment).from_select(
        src_match,
        columns=(CardPayment.booking_id, CardPayment.amount, getattr(CardPayment, disc_col)),
    )
    c_match = pgd.compile(q_match)
    assert "AS _pgd_src" not in c_match.sql

    # Explicit wrong discriminator is rejected at build time
    src_bad = pgd.select(Booking).columns(
        Booking.booking_id,
        pgd.lit(Decimal("12.50")).alias("amount"),
        pgd.lit(bank_v).alias(disc_col),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="discriminator column"):
        pgd.insert(CardPayment).from_select(
            src_bad,
            columns=(CardPayment.booking_id, CardPayment.amount, getattr(CardPayment, disc_col)),
        )


def test_sti_merge_injects_discriminator_and_blocks_wrong_variant_values() -> None:
    bank_v = BankTransfer.__pg_meta__.variant
    inh = CardPayment.__pg_meta__.inheritance
    assert inh is not None
    assert inh.discriminator_col is not None
    disc_col = inh.discriminator_col
    # Explicit WHEN NOT MATCHED INSERT auto-injects discriminator
    m = (
        pgd.merge(SoftDeleteCardPay)
        .using(SoftDeleteNote)
        .on((SoftDeleteCardPay.ref, SoftDeleteNote.body))
        .when_not_matched_insert(ref=SoftDeleteNote.body)
    )
    c = pgd.compile(m)
    assert "read_parity_kind_type_id" in c.sql
    assert SoftDeleteCardPay.__pg_meta__.variant in c.params

    # by_name=True WHEN NOT MATCHED INSERT does not complain about missing discriminator
    src_q = pgd.select(SoftDeleteNote).columns(SoftDeleteNote.body.alias("ref"))
    m_bn = (
        pgd.merge(SoftDeleteCardPay)
        .using(src_q)
        .on(SoftDeleteCardPay.ref)
        .when_not_matched_insert(by_name=True)
    )
    c_bn = pgd.compile(m_bn)
    assert "read_parity_kind_type_id" in c_bn.sql
    assert SoftDeleteCardPay.__pg_meta__.variant in c_bn.params

    # Wrong discriminator value in insert arm rejected
    with pytest.raises(pgd.errors.QueryBuildError, match="discriminator column"):
        (
            pgd.merge(CardPayment)
            .using(Booking)
            .on(CardPayment.booking_id)
            .when_not_matched_insert(
                booking_id=Booking.booking_id,
                amount=pgd.lit(Decimal("1.00")),
                **{disc_col: pgd.lit(bank_v)},
            )
        )

    # Updating discriminator column in matched / not-matched-by-source arms rejected
    with pytest.raises(pgd.errors.QueryBuildError, match="discriminator column"):
        (
            pgd.merge(CardPayment)
            .using(Booking)
            .on(CardPayment.booking_id)
            .when_matched_update(**{disc_col: pgd.lit(bank_v)})
        )

    with pytest.raises(pgd.errors.QueryBuildError, match="discriminator column"):
        (
            pgd.merge(CardPayment)
            .using(Booking)
            .on(CardPayment.booking_id)
            .when_not_matched_by_source_update(**{disc_col: pgd.lit(bank_v)})
        )

    # Inserting into STI root via MERGE rejected
    with pytest.raises(pgd.errors.QueryBuildError, match="STI root"):
        (
            pgd.merge(Payment)
            .using(Booking)
            .on(Payment.booking_id)
            .when_not_matched_insert(
                booking_id=Booking.booking_id,
                amount=pgd.lit(Decimal("1.00")),
            )
        )


def test_prepared_param_in_limit_and_offset_with_runtime_validation() -> None:
    pq = pgd.prepare(
        pgd.select(Room)
        .order_by(Room.room_id)
        .limit(pgd.param("n", int))
        .offset(pgd.param("skip", int))
    )
    bound = pgd.compile(pq.bind(n=10, skip=20))
    assert "LIMIT $1" in bound.sql
    assert "OFFSET $2" in bound.sql
    assert bound.params == (10, 20)

    # Lambda-prepared UntypedParamRef works too
    pq_lam = pgd.prepare(
        lambda n, skip: pgd.select(Room).order_by(Room.room_id).limit(n).offset(skip)
    )
    bound_lam = pgd.compile(pq_lam.bind(n=5, skip=0))
    assert bound_lam.params == (5, 0)

    # SetOp with parameterized limit/offset
    a = pgd.select(Room).columns(Room.room_id)
    b = pgd.select(Room).columns(Room.room_id)
    pq_u = pgd.prepare(pgd.union_all(a, b).order_by(Room.room_id).limit(pgd.param("n", int)))
    assert pgd.compile(pq_u.bind(n=3)).params == (3,)

    # Negative, None, and bool values rejected at bind time
    for bad in (-1, None, True):
        with pytest.raises(ValueError, match="limit\\(\\) requires a non-negative integer"):
            pgd.compile(pq.bind(n=bad, skip=0))  # ty: ignore[invalid-argument-type]
        with pytest.raises(ValueError, match="offset\\(\\) requires a non-negative integer"):
            pgd.compile(pq.bind(n=5, skip=bad))  # ty: ignore[invalid-argument-type]

    # Non-integer param rejected at build time
    with pytest.raises(pgd.errors.QueryBuildError, match="integer type"):
        pgd.select(Room).order_by(Room.room_id).limit(pgd.param("n", str))  # ty: ignore[invalid-argument-type]

    # Parameterized LIMIT still requires ORDER BY
    with pytest.raises(pgd.errors.QueryBuildError, match="LIMIT without ORDER BY"):
        pgd.compile(pgd.prepare(pgd.select(Room).limit(pgd.param("n", int))))
