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


@dataclass(frozen=True, slots=True)
class _DistinctBookingRefRooms:
    reference_code: str
    rooms: list[Room]


@dataclass(frozen=True, slots=True)
class _DistinctDormCodeRoomsLive:
    code: str
    rooms: list[Room]


async def test_distinct_lateral_fallback_through_on_limit_and_seek_before_live(
    pg_db: TestDB,
) -> None:
    """SELECT DISTINCT lateral fallback runs through=, on=, limit=, and seek_before().limit()."""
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
    dorms = await pg_db.all(
        pgd.insert(
            [
                Dormitory(
                    code=f"D{i}",
                    name=f"Dorm {i}",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 1, i),
                )
                for i in range(1, 6)
            ]
        ).returning(Dormitory)
    )
    rooms = await pg_db.all(
        pgd.insert(
            [
                Room(
                    dormitory_id=d.dormitory_id,
                    number=f"R{i}_{k}",
                    floor=k,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                )
                for i, d in enumerate(dorms, start=1)
                for k in (1, 2)
            ]
        ).returning(Room)
    )
    guest = await pg_db.one(
        pgd.insert(Guest(email="dist@d.pt", first_name="Ada", last_name="L")).returning(Guest)
    )
    booking = await pg_db.one(
        pgd.insert(
            Booking(
                dormitory_id=dorms[0].dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pgd.types.Range(date(2025, 2, 1), date(2025, 2, 10)),
                reference_code="BK-DIST",
            )
        ).returning(Booking)
    )
    await pg_db.execute(
        pgd.insert(
            [
                RoomAssignment(
                    room_id=rooms[0].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 2, 1), date(2025, 2, 3)),
                ),
                RoomAssignment(
                    room_id=rooms[0].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 2, 4), date(2025, 2, 6)),
                ),
                RoomAssignment(
                    room_id=rooms[1].room_id,
                    booking_id=booking.booking_id,
                    stay=pgd.types.Range(date(2025, 2, 7), date(2025, 2, 9)),
                ),
            ]
        )
    )

    # 1. DISTINCT lateral fallback (booking_id unprojected) + through= + limit=1
    q_through = (
        pgd.select(Booking)
        .distinct()
        .columns(Booking.reference_code)
        .include(
            pgd.include(
                Room, through=RoomAssignment, alias="rooms", order_by=Room.number.asc(), limit=2
            )
        )
        .order_by(Booking.reference_code.asc())
        .into(_DistinctBookingRefRooms)
    )
    res_through = await pg_db.one(q_through)
    assert (res_through.reference_code, [r.number for r in res_through.rooms]) == (
        "BK-DIST",
        ["R1_1", "R1_2"],
    )
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw_t = json.loads(await pg_db.json(q_through, mode=mode))
        assert [r["number"] for r in raw_t[0]["rooms"]] == ["R1_1", "R1_2"]

    # 2. DISTINCT lateral fallback (dormitory_id unprojected) + custom on= + limit=1 + seek_before
    q_on_seek = (
        pgd.select(Dormitory)
        .distinct()
        .columns(Dormitory.code)
        .order_by(Dormitory.code.asc())
        .include(
            pgd.include(
                Room,
                alias="rooms",
                on=(Room.dormitory_id == Dormitory.dormitory_id) & (Room.floor >= 2),
                order_by=Room.number.asc(),
                limit=1,
            )
        )
        .into(_DistinctDormCodeRoomsLive)
        .seek_before("D5")
        .limit(2)
    )
    page = await pg_db.all(q_on_seek)
    assert [(d.code, [r.number for r in d.rooms]) for d in page] == [
        ("D3", ["R3_2"]),
        ("D4", ["R4_2"]),
    ]
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw_p = json.loads(await pg_db.json(q_on_seek, mode=mode))
        assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw_p] == [
            ("D3", ["R3_2"]),
            ("D4", ["R4_2"]),
        ]

    # 3. DISTINCT lateral fallback with AliasedExpr & ExprBase ORDER BY in JsonMode.SERVER
    lcode = pgd.fn.lower(Dormitory.code).alias("code")
    for q_expr_ord, expected_codes in (
        (
            pgd.select(Dormitory)
            .distinct()
            .columns(lcode)
            .order_by(lcode.desc())
            .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
            .into(_DistinctDormCodeRoomsLive),
            ["d5", "d4", "d3", "d2", "d1"],
        ),
        (
            pgd.select(Dormitory)
            .distinct()
            .columns(lcode)
            .order_by(lcode.desc())
            .limit(2)
            .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
            .into(_DistinctDormCodeRoomsLive),
            ["d5", "d4"],
        ),
        (
            pgd.select(Dormitory)
            .distinct()
            .columns(lcode)
            .order_by(pgd.fn.lower(Dormitory.code).desc())
            .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
            .into(_DistinctDormCodeRoomsLive),
            ["d5", "d4", "d3", "d2", "d1"],
        ),
    ):
        rows_ord = await pg_db.all(q_expr_ord)
        assert [r.code for r in rows_ord] == expected_codes
        srv_ord = json.loads(await pg_db.json(q_expr_ord, mode=pgd.enums.JsonMode.SERVER))
        cli_ord = json.loads(await pg_db.json(q_expr_ord, mode=pgd.enums.JsonMode.CLIENT))
        assert srv_ord == cli_ord
        assert [r["code"] for r in srv_ord] == expected_codes
