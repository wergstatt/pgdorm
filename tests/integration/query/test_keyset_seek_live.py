"""Live PG tests for keyset pagination with NULLs, outer joins, includes, and seek_before."""

import json
from dataclasses import dataclass
from datetime import date

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
)


async def test_seek_two_nullable_columns_exhaustive_orders_and_cursors(pg_db: TestDB) -> None:
    """Exhaustively check seek_after/seek_before against full results across all NULL orders."""
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)
    seed_rows = [
        ("g1@d.pt", None, None),
        ("g2@d.pt", None, None),
        ("g3@d.pt", None, "feather"),
        ("g4@d.pt", None, "hay"),
        ("g5@d.pt", "DE", None),
        ("g6@d.pt", "DE", "feather"),
        ("g7@d.pt", "PT", None),
        ("g8@d.pt", "PT", "feather"),
        ("g9@d.pt", "PT", "hay"),
    ]
    await pg_db.execute(
        pgd.insert(
            [
                Guest(email=em, first_name="E", last_name="L", country=c, pillow=p)
                for em, c, p in seed_rows
            ]
        )
    )
    variants = (
        lambda col: col.asc(nulls_first=True),
        lambda col: col.asc(nulls_last=True),
        lambda col: col.desc(nulls_first=True),
        lambda col: col.desc(nulls_last=True),
    )
    for o1_fn in variants:
        for o2_fn in variants:
            order = (o1_fn(Guest.country), o2_fn(Guest.pillow), Guest.guest_id.asc())
            full = await pg_db.all(
                pgd.select(Guest)
                .columns(Guest.country, Guest.pillow, Guest.guest_id)
                .order_by(*order)
            )
            for idx, cursor in enumerate(full):
                after = await pg_db.all(
                    pgd.select(Guest)
                    .columns(Guest.country, Guest.pillow, Guest.guest_id)
                    .order_by(*order)
                    .seek_after(*cursor)
                )
                assert after == full[idx + 1 :]
                before = await pg_db.all(
                    pgd.select(Guest)
                    .columns(Guest.country, Guest.pillow, Guest.guest_id)
                    .order_by(*order)
                    .seek_before(*cursor)
                )
                assert before == full[:idx]


async def test_seek_after_and_before_on_left_joined_non_null_column(pg_db: TestDB) -> None:
    """Outer-joined columns preserve unmatched rows and accept None cursors."""
    await pg_db.create_all(Region, RoomCategoryType, Dormitory, Room)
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
    # Dorms 0 and 2 have rooms (floors 2 and 1); dorms 1, 3, 4 have no rooms -> room.floor is NULL.
    await pg_db.execute(
        pgd.insert(
            [
                Room(
                    dormitory_id=dorms[0].dormitory_id,
                    number="R1",
                    floor=2,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorms[2].dormitory_id,
                    number="R2",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorms[3].dormitory_id,
                    number="R3",
                    floor=2,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
            ]
        )
    )
    variants = (
        Room.floor.asc(nulls_first=True),
        Room.floor.asc(nulls_last=True),
        Room.floor.desc(nulls_first=True),
        Room.floor.desc(nulls_last=True),
    )
    for floor_order in variants:
        base = (
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Room.floor, Dormitory.dormitory_id)
            .order_by(floor_order, Dormitory.dormitory_id.asc())
        )
        full = await pg_db.all(base)
        assert any(floor is None for floor, _ in full)
        for idx, cursor in enumerate(full):
            assert await pg_db.all(base.seek_after(*cursor)) == full[idx + 1 :]
            assert await pg_db.all(base.seek_before(*cursor)) == full[:idx]


@dataclass(frozen=True, slots=True)
class _DormWithRoomsSeek:
    dormitory_id: int
    code: str
    rooms: list[Room]


async def test_seek_with_include_without_limit_all_read_modes(pg_db: TestDB) -> None:
    """include() with seek_after and seek_before works without limit() across all read modes."""
    await pg_db.create_all(Region, RoomCategoryType, Dormitory, Room)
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
                for i in range(1, 5)
            ]
        ).returning(Dormitory)
    )
    await pg_db.execute(
        pgd.insert(
            [
                Room(
                    dormitory_id=d.dormitory_id,
                    number=f"R{idx}",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                )
                for idx, d in enumerate(dorms, start=1)
            ]
        )
    )
    base = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.code)
        .order_by(Dormitory.dormitory_id.asc())
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .into(_DormWithRoomsSeek)
    )
    q_after = base.seek_after(dorms[1].dormitory_id)
    q_before = base.seek_before(dorms[2].dormitory_id)

    assert [(d.code, [r.number for r in d.rooms]) for d in await pg_db.all(q_after)] == [
        ("D3", ["R3"]),
        ("D4", ["R4"]),
    ]
    assert [(d.code, [r.number for r in d.rooms]) for d in await pg_db.all(q_before)] == [
        ("D1", ["R1"]),
        ("D2", ["R2"]),
    ]
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw_after = json.loads(await pg_db.json(q_after, mode=mode))
        assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw_after] == [
            ("D3", ["R3"]),
            ("D4", ["R4"]),
        ]
        raw_before = json.loads(await pg_db.json(q_before, mode=mode))
        assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw_before] == [
            ("D1", ["R1"]),
            ("D2", ["R2"]),
        ]


async def test_seek_before_with_limit_walks_same_pages_backward_and_forward(pg_db: TestDB) -> None:
    """seek_before().limit() walks pages backward in original query order (NULLs, DESC, mixed)."""
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)
    seed_rows = [
        ("g01@d.pt", "A", None, 10),
        ("g02@d.pt", "A", "DE", 20),
        ("g03@d.pt", "B", None, 10),
        ("g04@d.pt", "B", "PT", 30),
        ("g05@d.pt", "B", "PT", 10),
        ("g06@d.pt", "C", None, 20),
        ("g07@d.pt", "C", "DE", 30),
        ("g08@d.pt", "D", "PT", 20),
        ("g09@d.pt", "D", None, 30),
        ("g10@d.pt", "E", "DE", 10),
    ]
    await pg_db.execute(
        pgd.insert(
            [
                Guest(email=em, first_name=em[:3], last_name=ln, country=c, peanut_points=pts)
                for em, ln, c, pts in seed_rows
            ]
        )
    )
    bases = (
        pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()),
        pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.desc()),
        pgd.select(Guest)
        .columns(Guest.last_name, Guest.peanut_points, Guest.guest_id)
        .order_by(Guest.last_name.desc(), Guest.peanut_points.asc(), Guest.guest_id.asc()),
        pgd.select(Guest)
        .columns(Guest.country, Guest.peanut_points, Guest.guest_id)
        .order_by(
            Guest.country.asc(nulls_last=True), Guest.peanut_points.desc(), Guest.guest_id.asc()
        ),
        pgd.select(Guest)
        .columns(Guest.country, Guest.last_name, Guest.guest_id)
        .order_by(
            Guest.country.desc(nulls_first=True), Guest.last_name.asc(), Guest.guest_id.desc()
        ),
    )
    page_size = 3
    for base in bases:
        full = await pg_db.all(base)
        # Walk forward page-by-page with seek_after().limit()
        fwd_pages: list[list[tuple[object, ...]]] = []
        cursor: tuple[object, ...] | None = None
        while True:
            q = (
                base.limit(page_size)
                if cursor is None
                else base.seek_after(*cursor).limit(page_size)
            )
            page = await pg_db.all(q)
            if not page:
                break
            fwd_pages.append(page)
            cursor = page[-1]
        assert [row for p in fwd_pages for row in p] == full

        # Walk backward from each page's first row using seek_before().limit()
        for page_idx in range(1, len(fwd_pages)):
            prev_page = await pg_db.all(base.seek_before(*fwd_pages[page_idx][0]).limit(page_size))
            assert prev_page == fwd_pages[page_idx - 1]

    # Plain full-table hydration + JSON modes with seek_before().limit()
    q_prev_full = pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_before(8).limit(3)
    assert [g.guest_id for g in await pg_db.all(q_prev_full)] == [5, 6, 7]
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        rows_json = json.loads(await pg_db.json(q_prev_full, mode=mode))
        assert [r["guest_id"] for r in rows_json] == [5, 6, 7]


async def test_seek_before_with_limit_and_include_all_read_modes(pg_db: TestDB) -> None:
    """seek_before().limit() with include() returns the previous page across all 3 read modes."""
    await pg_db.create_all(Region, RoomCategoryType, Dormitory, Room)
    dorms = await pg_db.all(
        pgd.insert(
            [
                Dormitory(
                    code=f"D{i:02d}",
                    name=f"Dorm {i}",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 1, i),
                )
                for i in range(1, 9)
            ]
        ).returning(Dormitory)
    )
    await pg_db.execute(
        pgd.insert(
            [
                Room(
                    dormitory_id=d.dormitory_id,
                    number=f"R{idx}",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                )
                for idx, d in enumerate(dorms, start=1)
            ]
        )
    )
    base = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.code)
        .order_by(Dormitory.dormitory_id.asc())
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .into(_DormWithRoomsSeek)
    )
    # Cursor at D07 (dorms[6]) with limit(3) -> previous page is D04, D05, D06 in ASC order
    q_prev = base.seek_before(dorms[6].dormitory_id).limit(3)
    expected = [("D04", ["R4"]), ("D05", ["R5"]), ("D06", ["R6"])]
    assert [(d.code, [r.number for r in d.rooms]) for d in await pg_db.all(q_prev)] == expected
    for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
        raw = json.loads(await pg_db.json(q_prev, mode=mode))
        assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw] == expected

    # DISTINCT + include() + seek_before().limit() also works in SERVER JSON
    q_dist = (
        pgd.select(Dormitory)
        .distinct()
        .columns(Dormitory.dormitory_id, Dormitory.code)
        .order_by(Dormitory.dormitory_id.asc())
        .include(pgd.include(Room, alias="rooms", order_by=Room.number.asc()))
        .into(_DormWithRoomsSeek)
        .seek_before(dorms[6].dormitory_id)
        .limit(3)
    )
    assert [(d.code, [r.number for r in d.rooms]) for d in await pg_db.all(q_dist)] == expected
    raw_dist = json.loads(await pg_db.json(q_dist, mode=pgd.enums.JsonMode.SERVER))
    assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw_dist] == expected
