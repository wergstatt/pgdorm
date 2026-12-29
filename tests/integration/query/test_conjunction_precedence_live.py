"""Live PostgreSQL tests for AND/OR precedence across joins, includes, and default filters."""

import json
import random
from dataclasses import dataclass
from datetime import date

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Dormitory,
    Region,
    Room,
    RoomAvailability,
    RoomCategory,
    RoomCategoryType,
)


@dataclass(frozen=True, slots=True)
class _DormWithRooms:
    dormitory_id: int
    code: str
    rooms: list[Room]


async def _seed_dorms_and_rooms(pg_db: TestDB) -> tuple[list[Dormitory], list[Room]]:
    await pg_db.create_all(Region, RoomCategoryType, Dormitory, Room, RoomAvailability)
    dorms = await pg_db.all(
        pgd.insert(
            [
                Dormitory(
                    code="D-A",
                    name="Alpha",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 1, 1),
                ),
                Dormitory(
                    code="D-B",
                    name="Beta",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 1, 2),
                ),
                Dormitory(
                    code="D-C",
                    name="Empty",
                    city="Faro",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 1, 3),
                ),
            ]
        ).returning(Dormitory)
    )
    rooms = await pg_db.all(
        pgd.insert(
            [
                Room(
                    dormitory_id=dorms[0].dormitory_id,
                    number="A1",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorms[0].dormitory_id,
                    number="A3",
                    floor=3,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=4,
                ),
                Room(
                    dormitory_id=dorms[1].dormitory_id,
                    number="B2",
                    floor=2,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=3,
                ),
                Room(
                    dormitory_id=dorms[1].dormitory_id,
                    number="B4",
                    floor=4,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=5,
                ),
            ]
        ).returning(Room)
    )
    return dorms, rooms


async def test_or_default_filter_and_where_isolation_across_joins_and_includes(
    pg_db: TestDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    dorms, _rooms = await _seed_dorms_and_rooms(pg_db)
    da, db, dc = dorms
    # OR condition in __default_filter__: only floor 1 or floor 2 are visible
    monkeypatch.setattr(
        Room,
        "__default_filter__",
        classmethod(lambda cls: (cls.floor == 1) | (cls.floor == 2)),
    )
    or_where = (Room.max_guests == 2) | (Room.max_guests == 3)

    # 1. INNER JOIN & LEFT JOIN (both auto-FK and explicit on=) must never cross parents
    inner_rows = await pg_db.all(
        pgd.select(Dormitory)
        .join(Room)
        .columns(Dormitory.code, Room.number)
        .order_by(Dormitory.code.asc(), Room.number.asc())
    )
    assert inner_rows == [("D-A", "A1"), ("D-B", "B2")]

    left_rows = await pg_db.all(
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.code, Room.number)
        .order_by(Dormitory.code.asc(), Room.number.asc(nulls_last=True))
    )
    assert left_rows == [("D-A", "A1"), ("D-B", "B2"), ("D-C", None)]

    on_rows = await pg_db.all(
        pgd.select(Dormitory)
        .left_join(Room, on=Room.dormitory_id == Dormitory.dormitory_id)
        .columns(Dormitory.code, Room.number)
        .order_by(Dormitory.code.asc(), Room.number.asc(nulls_last=True))
    )
    assert on_rows == [("D-A", "A1"), ("D-B", "B2"), ("D-C", None)]

    # 2. semi_join / anti_join / every_join with OR where= and OR __default_filter__
    semi_codes = [
        r.code
        for r in await pg_db.all(
            pgd.select(Dormitory).semi_join(Room, where=or_where).order_by(Dormitory.code.asc())
        )
    ]
    assert semi_codes == ["D-A", "D-B"]

    anti_codes = [
        r.code
        for r in await pg_db.all(
            pgd.select(Dormitory).anti_join(Room, where=or_where).order_by(Dormitory.code.asc())
        )
    ]
    assert anti_codes == ["D-C"]

    every_codes = [
        r.code
        for r in await pg_db.all(
            pgd.select(Dormitory)
            .every_join(Room, where=Room.max_guests <= 2, require_non_empty=True)
            .order_by(Dormitory.code.asc())
        )
    ]
    assert every_codes == ["D-A"]

    # 3. include() with & without limit across objects, JsonMode.SERVER, and JsonMode.CLIENT
    for lim in (None, 5):
        q = (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.code)
            .include(
                pgd.include(
                    Room, alias="rooms", where=or_where, limit=lim, order_by=Room.number.asc()
                )
            )
            .order_by(Dormitory.dormitory_id.asc())
            .into(_DormWithRooms)
        )
        obj_res = await pg_db.all(q)
        assert [(d.code, [r.number for r in d.rooms]) for d in obj_res] == [
            ("D-A", ["A1"]),
            ("D-B", ["B2"]),
            ("D-C", []),
        ]
        for mode in (pgd.enums.JsonMode.SERVER, pgd.enums.JsonMode.CLIENT):
            raw = json.loads(await pg_db.json(q, mode=mode))
            assert [(d["code"], [r["number"] for r in d["rooms"]]) for d in raw] == [
                ("D-A", ["A1"]),
                ("D-B", ["B2"]),
                ("D-C", []),
            ]
    assert da.dormitory_id < db.dormitory_id < dc.dormitory_id


async def test_randomized_or_predicates_match_python_oracle(pg_db: TestDB) -> None:
    """Compare random OR/AND child filters on join(), include(), and semi_join() to Python."""
    dorms, rooms = await _seed_dorms_and_rooms(pg_db)
    rng = random.Random(20260401)  # noqa: S311
    atoms = [
        (Room.floor == 1, lambda r: r.floor == 1),
        (Room.floor == 2, lambda r: r.floor == 2),
        (Room.floor >= 3, lambda r: r.floor >= 3),
        (Room.max_guests <= 2, lambda r: r.max_guests <= 2),
        (Room.max_guests >= 4, lambda r: r.max_guests >= 4),
    ]
    for _ in range(12):
        (e1, f1), (e2, f2), (e3, f3) = rng.sample(atoms, 3)
        pred = (e1 | e2) | (e2 & e3)
        matched = {r.room_id for r in rooms if (f1(r) or f2(r)) or (f2(r) and f3(r))}

        expected_pairs = sorted(
            (d.code, r.number)
            for d in dorms
            for r in rooms
            if r.dormitory_id == d.dormitory_id and r.room_id in matched
        )
        got_join = await pg_db.all(
            pgd.select(Dormitory)
            .join(Room, on=(Room.dormitory_id == Dormitory.dormitory_id) & pred)
            .columns(Dormitory.code, Room.number)
            .order_by(Dormitory.code.asc(), Room.number.asc())
        )
        assert got_join == expected_pairs

        expected_semi = sorted(
            {
                d.code
                for d in dorms
                if any(r.dormitory_id == d.dormitory_id and r.room_id in matched for r in rooms)
            }
        )
        got_semi = [
            d.code
            for d in await pg_db.all(
                pgd.select(Dormitory).semi_join(Room, where=pred).order_by(Dormitory.code.asc())
            )
        ]
        assert got_semi == expected_semi

        expected_inc = [
            (
                d.code,
                sorted(
                    r.number
                    for r in rooms
                    if r.dormitory_id == d.dormitory_id and r.room_id in matched
                ),
            )
            for d in sorted(dorms, key=lambda x: x.dormitory_id)
        ]
        q_inc = (
            pgd.select(Dormitory)
            .columns(Dormitory.dormitory_id, Dormitory.code)
            .include(
                pgd.include(Room, alias="rooms", where=pred, limit=10, order_by=Room.number.asc())
            )
            .order_by(Dormitory.dormitory_id.asc())
            .into(_DormWithRooms)
        )
        got_inc = [(d.code, [r.number for r in d.rooms]) for d in await pg_db.all(q_inc)]
        assert got_inc == expected_inc
