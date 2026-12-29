"""Live PostgreSQL tests for `Select.include(..., through=...)` bridge deduplication."""

import json
from dataclasses import dataclass
from datetime import date

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    BookingChannelType,
    BookingStatusType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
)


@dataclass(frozen=True, slots=True)
class _BookingWithRoomsLive:
    booking_id: int
    reference_code: str
    rooms: list[Room]


async def test_include_through_non_unique_bridge_deduplicates_children_and_limit(
    pg_db: TestDB,
) -> None:
    """Repeated bridge rows for the same (parent, child) pair return each child once."""
    await pg_db.create_all(
        Region,
        RoomCategoryType,
        SpeciesType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        Dormitory,
        Room,
        Guest,
        Booking,
        RoomAssignment,
    )
    dorm = await pg_db.one(
        pgd.insert(
            Dormitory(
                code="D1",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 1, 1),
            )
        ).returning(Dormitory)
    )
    rooms = await pg_db.all(
        pgd.insert(
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="R1",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="R2",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="R3",
                    floor=2,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=2,
                ),
            ]
        ).returning(Room)
    )
    guest = await pg_db.one(
        pgd.insert(Guest(email="a@d.pt", first_name="Ada", last_name="L")).returning(Guest)
    )
    booking = await pg_db.one(
        pgd.insert(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pgd.types.Range(date(2025, 1, 1), date(2025, 1, 20)),
                reference_code="BK-1",
            )
        ).returning(Booking)
    )
    # Assign room R1 THREE times (disjoint stays), R2 twice, and R3 once to the SAME booking
    await pg_db.execute(
        pgd.insert(
            [
                RoomAssignment(
                    room_id=rooms[0].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 1), date(2025, 1, 3)),
                ),
                RoomAssignment(
                    room_id=rooms[0].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 4), date(2025, 1, 6)),
                ),
                RoomAssignment(
                    room_id=rooms[0].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 7), date(2025, 1, 9)),
                ),
                RoomAssignment(
                    room_id=rooms[1].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 10), date(2025, 1, 12)),
                ),
                RoomAssignment(
                    room_id=rooms[1].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 13), date(2025, 1, 15)),
                ),
                RoomAssignment(
                    room_id=rooms[2].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 1, 16), date(2025, 1, 18)),
                ),
            ]
        )
    )

    # 1. Without limit: each distinct room appears once across all 3 read modes
    q_all = (
        pgd.select(Booking)
        .columns(Booking.booking_id, Booking.reference_code)
        .include(
            pgd.include(Room, through=RoomAssignment, alias="rooms", order_by=Room.number.asc())
        )
        .into(_BookingWithRoomsLive)
    )
    row_obj = await pg_db.one(q_all)
    assert [r.number for r in row_obj.rooms] == ["R1", "R2", "R3"]
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw = json.loads(await pg_db.json(q_all, mode=mode))
        assert [r["number"] for r in raw[0]["rooms"]] == ["R1", "R2", "R3"]

    # 2. With limit=2: returns 2 DISTINCT rooms (R1, R2), not [R1, R1]
    q_lim = (
        pgd.select(Booking)
        .columns(Booking.booking_id, Booking.reference_code)
        .include(
            pgd.include(
                Room, through=RoomAssignment, alias="rooms", order_by=Room.number.asc(), limit=2
            )
        )
        .into(_BookingWithRoomsLive)
    )
    row_lim = await pg_db.one(q_lim)
    assert [r.number for r in row_lim.rooms] == ["R1", "R2"]
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw_lim = json.loads(await pg_db.json(q_lim, mode=mode))
        assert [r["number"] for r in raw_lim[0]["rooms"]] == ["R1", "R2"]
