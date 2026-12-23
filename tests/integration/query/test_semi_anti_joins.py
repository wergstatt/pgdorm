from datetime import date

import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Room,
    RoomCategory,
    Task,
)


@pytest.mark.integration
async def test_semi_and_anti_join_execution_null_safety_and_explain(dorm_db: pg.Pool) -> None:
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="NORTH",
                name="North Wing",
                city="Berlin",
                country="DE",
                timezone="Europe/Berlin",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    rooms = await dorm_db.all(
        pg.insert_many(
            Room,
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="N-101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="N-102",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="N-103",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
            ],
        ).returning(Room)
    )

    # Room N-101 has TWO notes (proves semi_join does not duplicate rows).
    # One note has room_id=None (proves anti_join is NULL-safe unlike NOT IN).
    await dorm_db.execute(
        pg.insert_many(
            FrontDeskNote,
            [
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=rooms[0].room_id,
                    message="urgent",
                ),
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=rooms[0].room_id,
                    message="archived",
                ),
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=rooms[1].room_id,
                    message="urgent",
                ),
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=None,
                    message="general",
                ),
            ],
        )
    )

    # 1. semi_join returns each matching room exactly once (no 2x duplication on N-101).
    flagged = await dorm_db.all(
        pg.select(Room)
        .semi_join(FrontDeskNote, where=FrontDeskNote.message == "urgent")
        .order_by(Room.number.asc())
    )
    assert [r.number for r in flagged] == ["N-101", "N-102"]

    # 2. anti_join is strictly NULL-safe: N-103 has no notes even though a NULL-room note exists.
    quiet_rooms = await dorm_db.all(
        pg.select(Room).anti_join(FrontDeskNote).order_by(Room.number.asc())
    )
    assert [r.number for r in quiet_rooms] == ["N-103"]

    # 3. Planner flattens EXISTS / NOT EXISTS into native join plans (zero correlated SubPlan).
    semi_plan = await dorm_db.explain(pg.select(Room).semi_join(FrontDeskNote))
    anti_plan = await dorm_db.explain(pg.select(Room).anti_join(FrontDeskNote))
    assert '"SubPlan"' not in semi_plan.raw_json
    assert '"SubPlan"' not in anti_plan.raw_json
    assert "Anti" in anti_plan.raw_json


@pytest.mark.integration
async def test_every_join_null_safety_and_vacuous_truth(dorm_db: pg.Pool) -> None:
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="SOUTH",
                name="South Wing",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    r_null, r_all_bram, r_mixed, _r_empty = await dorm_db.all(
        pg.insert_many(
            Room,
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="S-101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="S-102",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="S-103",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="S-104",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
            ],
        ).returning(Room)
    )
    await dorm_db.execute(
        pg.insert_many(
            CleaningTask,
            [
                # S-101 has one matching task and one NULL claimed_by task -> must NOT pass!
                CleaningTask(room_id=r_null.room_id, summary="sweep", claimed_by="Bram"),
                CleaningTask(room_id=r_null.room_id, summary="mop", claimed_by=None),
                # S-102 has only Bram tasks -> passes both modes
                CleaningTask(room_id=r_all_bram.room_id, summary="dust", claimed_by="Bram"),
                # S-103 has a non-Bram task -> fails both modes
                CleaningTask(room_id=r_mixed.room_id, summary="towels", claimed_by="Gerald"),
                # S-104 has zero tasks -> vacuously true unless require_non_empty=True
            ],
        )
    )

    vacuous = await dorm_db.all(
        pg.select(Room)
        .every_join(Task, where=Task.claimed_by == "Bram")
        .order_by(Room.number.asc())
    )
    assert [r.number for r in vacuous] == ["S-102", "S-104"]

    strict = await dorm_db.all(
        pg.select(Room)
        .every_join(Task, where=Task.claimed_by == "Bram", require_non_empty=True)
        .order_by(Room.number.asc())
    )
    assert [r.number for r in strict] == ["S-102"]
