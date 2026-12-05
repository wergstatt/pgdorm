from datetime import date, time
from decimal import Decimal

import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    Booking,
    BookingChannel,
    BookingChannelType,
    BookingStatus,
    BookingStatusType,
    CardPayment,
    Dormitory,
    DormitoryHeadcount,
    DormitoryRevenue,
    Guest,
    LoyaltyTierType,
    Payment,
    PaymentMethodType,
    Region,
    SpeciesType,
)

pytestmark = pytest.mark.integration


async def test_view_and_materialized_view_live_pg18(pg_db: pg.Pool) -> None:
    from tests.test_support.factories import ensure_front_desk_unaccent

    await ensure_front_desk_unaccent(pg_db)
    await pg_db.create_all(
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        PaymentMethodType,
        Region,
        Dormitory,
        Guest,
        Booking,
        Payment,
        DormitoryHeadcount,
        DormitoryRevenue,
    )

    region = await pg_db.one(
        pg.insert(Region).values(Region(code="SAV", name="Savanna")).returning(Region)
    )
    dorm = await pg_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=region.region_id,
                code="DORM-V1",
                name="Baobab Lodge",
                city="Nairobi",
                country="KE",
                timezone="Africa/Nairobi",
                check_in=time(14, 0),
                check_out=time(11, 0),
                city_tax=Decimal("2.50"),
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    guest = await pg_db.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="view.guest@dorm.example",
                first_name="Jumbo",
                last_name="View",
            )
        )
        .returning(Guest)
    )
    booking = await pg_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 5)),
                reference_code="REF-VIEW-1",
            )
        )
        .returning(Booking)
    )
    await pg_db.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("250.00"),
                card_last4="4242",
            )
        )
    )

    # Regular view reflects live writes immediately
    headcounts = await pg_db.all(pg.select(DormitoryHeadcount))
    assert len(headcounts) == 1
    assert headcounts[0].dormitory_id == dorm.dormitory_id
    assert headcounts[0].booking_count == 1

    # Materialized view is empty until refreshed (created before rows were inserted)
    revs_before = await pg_db.all(pg.select(DormitoryRevenue))
    assert revs_before == []

    # Non-concurrent refresh populates the materialized view
    await pg_db.refresh(DormitoryRevenue)
    revs_after = await pg_db.all(pg.select(DormitoryRevenue))
    assert len(revs_after) == 1
    assert revs_after[0].dormitory_id == dorm.dormitory_id
    assert revs_after[0].payment_count == 1
    assert revs_after[0].total_revenue == Decimal("250.00")

    # Add a second payment and refresh CONCURRENTLY via pg.refresh helper
    await pg_db.execute(
        pg.insert(CardPayment).values(
            CardPayment(
                booking_id=booking.booking_id,
                amount=Decimal("100.50"),
                card_last4="1111",
            )
        )
    )
    await pg.refresh(pg_db, DormitoryRevenue, concurrently=True)
    revs_conc = await pg_db.all(pg.select(DormitoryRevenue))
    assert len(revs_conc) == 1
    assert revs_conc[0].payment_count == 2
    assert revs_conc[0].total_revenue == Decimal("350.50")

    # Drop views cleanly via drop_all
    await pg_db.drop_all(DormitoryHeadcount, DormitoryRevenue)
