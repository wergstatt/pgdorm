from datetime import UTC, datetime
from decimal import Decimal
from typing import assert_type

import pytest

import pgdorm as pgd
from pgdorm import Col
from pgdorm import typing as pgt
from pgdorm.model import BoundCol
from tests.test_support.dorm import (
    Guest,
    GuestReview,
    PaymentMethodType,
    SecurityAlert,
)


def verify_mixin_types() -> None:
    assert_type(SecurityAlert.logged_by, BoundCol[SecurityAlert, str])
    assert_type(SecurityAlert.shift_code, BoundCol[SecurityAlert, str])
    assert_type(SecurityAlert.security_alert_id, BoundCol[SecurityAlert, int])
    assert_type(GuestReview.created_at, BoundCol[GuestReview, datetime])

    alert = SecurityAlert(
        wing="EAST",
        dormitory_id=1,
        message="Hi",
        logged_by="ada",
        shift_code="NIGHT",
    )
    assert_type(alert.logged_by, str)
    assert_type(alert.shift_code, str)
    assert_type(alert.message, str)

    review = GuestReview(
        guest_id=1,
        title="Hi",
        body="Great stay",
        score=Decimal("9.0"),
    )
    assert_type(review.created_at, datetime)
    assert_type(review.score, Decimal)

    guest = Guest(email="ada@dorm.test", first_name="Ada", last_name="Tusk")
    assert_type(guest.full_name, str)
    assert_type(guest.created_at, datetime)

    q_alert = (
        pgd.select(SecurityAlert)
        .where((SecurityAlert.logged_by == "ada") & (SecurityAlert.shift_code == "NIGHT"))
        .order_by(SecurityAlert.security_alert_id.desc())
    )
    assert_type(q_alert, pgt.Select[SecurityAlert])

    q_review = (
        pgd.select(GuestReview)
        .where(GuestReview.created_at <= datetime.now(UTC))
        .order_by(GuestReview.created_at.desc())
    )
    assert_type(q_review, pgt.Select[GuestReview])


@pytest.mark.negative_guardrail
def verify_combined_abstract_mixin_types() -> None:
    class Audited(pgd.Table, abstract=True):
        created_at: Col[datetime] = pgd.created_at()
        actor: Col[str] = pgd.col(default="system")

    class SoftDelete(pgd.Table, abstract=True):
        deleted: Col[bool] = pgd.col(default=False)

    class Note(Audited, SoftDelete, schema="app"):
        note_id: Col[int] = pgd.pk()
        body: Col[str] = pgd.col()

    class ReverseNote(SoftDelete, Audited, schema="app"):
        reverse_note_id: Col[int] = pgd.pk()
        body: Col[str] = pgd.col()

    class LedgerEntry(Audited, SoftDelete, schema="app"):
        ledger_entry_id: Col[int] = pgd.pk()
        payment_method_type_id: Col[PaymentMethodType] = pgd.discriminator(PaymentMethodType)
        amount: Col[Decimal] = pgd.col()

    class CardExtras(pgd.Table, abstract=True):
        issuer: Col[str] = pgd.col(default="visa")

    class CardLedgerEntry(CardExtras, LedgerEntry, variant=PaymentMethodType.CARD):
        card_last4: Col[str] = pgd.col()

    assert_type(Note.note_id, BoundCol[Note, int])
    assert_type(Note.created_at, BoundCol[Note, datetime])
    assert_type(Note.actor, BoundCol[Note, str])
    assert_type(Note.deleted, BoundCol[Note, bool])
    assert_type(Note.body, BoundCol[Note, str])

    note = Note(body="hello", actor="ada")
    assert_type(note, Note)
    assert_type(note.created_at, datetime)
    assert_type(note.actor, str)
    assert_type(note.deleted, bool)
    assert_type(note.body, str)

    rev = ReverseNote(body="world", deleted=True)
    assert_type(rev, ReverseNote)
    assert_type(rev.created_at, datetime)
    assert_type(rev.deleted, bool)

    card = CardLedgerEntry(amount=Decimal("12.50"), card_last4="4242")
    assert_type(card, CardLedgerEntry)
    assert_type(card.issuer, str)
    assert_type(card.actor, str)
    assert_type(card.deleted, bool)
    assert_type(card.card_last4, str)

    q_notes = pgd.select(Note).where((Note.deleted.is_false()) & (Note.actor == "ada"))
    assert_type(q_notes, pgt.Select[Note])

    with pytest.raises(pgd.errors.SchemaLintError):

        class MissingPkNote(Audited, SoftDelete, schema="app"):
            pass
