import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import ALL_TABLES, Booking, BookingStatus
from tests.test_support.factories import seed_full_dorm

pytestmark = pytest.mark.integration


async def test_front_desk_amendment_restamps_updated_at_but_never_created_at(
    dorm_db: TestDB,
) -> None:
    seed = await seed_full_dorm(dorm_db)
    booking = seed.bookings[0]
    assert booking.updated_at == booking.created_at  # one INSERT transaction, one clock

    async with dorm_db.trace() as tr:
        amended = await dorm_db.one(
            pg.update(Booking)
            .set(booking_status_type_id=BookingStatus.CHECKED_IN)
            .where(Booking.booking_id == booking.booking_id)
            .returning(Booking)
        )
    assert tr.rtts == 1
    assert amended.created_at == booking.created_at
    assert amended.updated_at > booking.updated_at


async def test_stamp_columns_round_trip_through_migrations_without_drift(dorm_db: TestDB) -> None:
    plan = await pgm.plan_migration(dorm_db, ALL_TABLES, schema=dorm_db.schema)
    touched = {
        step.target_table
        for step in plan.steps
        if step.op_kind not in ("drop_index", "create_index")
    }
    assert not touched & {"guest", "booking"}, plan.steps
