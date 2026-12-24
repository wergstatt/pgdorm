from datetime import UTC, datetime
from decimal import Decimal
from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import BoundCol
from tests.test_support.dorm import Guest, GuestReview, SecurityAlert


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
