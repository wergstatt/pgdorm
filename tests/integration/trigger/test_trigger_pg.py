from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    Booking,
    BookingStatus,
    Dormitory,
    Guest,
    GuestReviewArchive,
    KeycardIssue,
    LoyaltyTierType,
    Region,
    SecurityAlert,
    SecurityShift,
    SpeciesType,
)

pytestmark = pytest.mark.integration


async def test_booking_immutable_columns_and_stamp_triggers(dorm_db: pg.Pool) -> None:
    region = await dorm_db.one(
        pg.insert(Region).values(Region(code="TRIG", name="Trigger Region")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=region.region_id,
                code="TDORM",
                name="Trigger Dorm",
                city="Nairobi",
                country="KE",
                timezone="Africa/Nairobi",
                opened_on=date(2020, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="trig@dorm.example", first_name="Trudy", last_name="Guard"))
        .returning(Guest)
    )
    booking = await dorm_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pg.Range(lower=date(2026, 5, 1), upper=date(2026, 5, 5)),
                reference_code="REF-IMMUT-1",
            )
        )
        .returning(Booking)
    )
    assert booking.updated_at is not None

    with pytest.raises(pg.RestrictViolationError, match="reference_code"):
        await dorm_db.execute(
            pg.update(Booking)
            .set(Booking.reference_code.to("REF-CHANGED"))
            .where(Booking.booking_id == booking.booking_id)
        )

    updated = await dorm_db.one(
        pg.update(Booking)
        .set(Booking.booking_status_type_id.to(BookingStatus.CHECKED_IN))
        .where(Booking.booking_id == booking.booking_id)
        .returning(Booking)
    )
    assert updated.booking_status_type_id == BookingStatus.CHECKED_IN
    assert updated.updated_at >= booking.updated_at


async def test_guest_review_archive_forbid_update_and_delete(pg_db: pg.Pool) -> None:
    from tests.test_support.factories import ensure_front_desk_unaccent

    await ensure_front_desk_unaccent(pg_db)
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReviewArchive)
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(Guest(email="arch@dorm.example", first_name="Archie", last_name="Log"))
        .returning(Guest)
    )
    row = await pg_db.one(
        pg.insert(GuestReviewArchive)
        .values(GuestReviewArchive(guest_id=guest.guest_id, title="Quiet", score=Decimal("4.5")))
        .returning(GuestReviewArchive)
    )

    with pytest.raises(pg.RestrictViolationError, match="append-only"):
        await pg_db.execute(
            pg.update(GuestReviewArchive)
            .set(GuestReviewArchive.title.to("Tampered"))
            .where(GuestReviewArchive.guest_review_archive_id == row.guest_review_archive_id)
        )

    with pytest.raises(pg.RestrictViolationError, match="append-only"):
        await pg_db.execute(
            pg.delete(GuestReviewArchive).where(
                GuestReviewArchive.guest_review_archive_id == row.guest_review_archive_id
            )
        )


async def test_mixin_closed_shift_guard_propagates_to_partitioned_tables(dorm_db: pg.Pool) -> None:
    region = await dorm_db.one(
        pg.insert(Region).values(Region(code="SEC", name="Security Region")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=region.region_id,
                code="SDORM",
                name="Security Dorm",
                city="Nairobi",
                country="KE",
                timezone="Africa/Nairobi",
                opened_on=date(2020, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="sec@dorm.example", first_name="Sam", last_name="Sentry"))
        .returning(Guest)
    )
    shift = await dorm_db.one(
        pg.insert(SecurityShift)
        .values(SecurityShift(shift_code="NIGHT-01", closed_at=None))
        .returning(SecurityShift)
    )

    alert = await dorm_db.one(
        pg.insert(SecurityAlert)
        .values(
            SecurityAlert(
                wing="NORTH",
                dormitory_id=dorm.dormitory_id,
                message="Gate open",
                logged_by="warden",
                shift_code="NIGHT-01",
            )
        )
        .returning(SecurityAlert)
    )
    assert alert.shift_code == "NIGHT-01"

    keycard = await dorm_db.one(
        pg.insert(KeycardIssue)
        .values(
            KeycardIssue(
                guest_id=guest.guest_id,
                badge_code="BADGE-1",
                logged_by="warden",
                shift_code="NIGHT-01",
            )
        )
        .returning(KeycardIssue)
    )
    assert keycard.shift_code == "NIGHT-01"

    await dorm_db.execute(
        pg.update(SecurityShift)
        .set(SecurityShift.closed_at.to(datetime.now(UTC)))
        .where(SecurityShift.security_shift_id == shift.security_shift_id)
    )

    with pytest.raises(pg.RestrictViolationError, match="closed security shift"):
        await dorm_db.execute(
            pg.insert(SecurityAlert).values(
                SecurityAlert(
                    wing="NORTH",
                    dormitory_id=dorm.dormitory_id,
                    message="Late entry",
                    logged_by="warden",
                    shift_code="NIGHT-01",
                )
            )
        )

    with pytest.raises(pg.RestrictViolationError, match="closed security shift"):
        await dorm_db.execute(
            pg.insert(KeycardIssue).values(
                KeycardIssue(
                    guest_id=guest.guest_id,
                    badge_code="BADGE-2",
                    logged_by="warden",
                    shift_code="NIGHT-01",
                )
            )
        )
