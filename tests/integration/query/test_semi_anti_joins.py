import pytest

import pgdorm as pgd
from pgdorm.testing import create, make_factory
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Room,
    Task,
)


@pytest.mark.integration
async def test_semi_and_anti_join_execution_null_safety_and_explain(dorm_db: pgd.Pool) -> None:
    dorm = await create(dorm_db, Dormitory, code="NORTH")
    room_f = make_factory(Room, defaults=lambda n: {"number": f"N-{100 + n}"})
    r1, r2, _r3 = await room_f.create_many(dorm_db, 3, dormitory=dorm)

    # Room N-101 has TWO notes (proves semi_join does not duplicate rows).
    # One note has room_id=None (proves anti_join is NULL-safe unlike NOT IN).
    await make_factory(FrontDeskNote).create_many(
        dorm_db,
        [
            {"room": r1, "message": "urgent"},
            {"room": r1, "message": "archived"},
            {"room": r2, "message": "urgent"},
            {"room": None, "message": "general"},
        ],
        dormitory=dorm,
    )

    # 1. semi_join returns each matching room exactly once (no 2x duplication on N-101).
    flagged = await dorm_db.all(
        pgd.select(Room)
        .semi_join(FrontDeskNote, where=FrontDeskNote.message == "urgent")
        .order_by(Room.number.asc())
    )
    assert [r.number for r in flagged] == ["N-101", "N-102"]

    # 2. anti_join is strictly NULL-safe: N-103 has no notes even though a NULL-room note exists.
    quiet_rooms = await dorm_db.all(
        pgd.select(Room).anti_join(FrontDeskNote).order_by(Room.number.asc())
    )
    assert [r.number for r in quiet_rooms] == ["N-103"]

    # 3. Planner flattens EXISTS / NOT EXISTS into native join plans (zero correlated SubPlan).
    semi_plan = await dorm_db.explain(pgd.select(Room).semi_join(FrontDeskNote))
    anti_plan = await dorm_db.explain(pgd.select(Room).anti_join(FrontDeskNote))
    assert '"SubPlan"' not in semi_plan.raw_json
    assert '"SubPlan"' not in anti_plan.raw_json
    assert "Anti" in anti_plan.raw_json


@pytest.mark.integration
async def test_every_join_null_safety_and_vacuous_truth(dorm_db: pgd.Pool) -> None:
    dorm = await create(dorm_db, Dormitory, code="SOUTH")
    room_f = make_factory(Room, defaults=lambda n: {"number": f"S-{100 + n}"})
    r_null, r_all_bram, r_mixed, _r_empty = await room_f.create_many(dorm_db, 4, dormitory=dorm)
    await make_factory(CleaningTask).create_many(
        dorm_db,
        [
            # S-101 has one matching task and one NULL claimed_by task -> must NOT pass!
            {"room": r_null, "claimed_by": "Bram"},
            {"room": r_null, "claimed_by": None},
            # S-102 has only Bram tasks -> passes both modes
            {"room": r_all_bram, "claimed_by": "Bram"},
            # S-103 has a non-Bram task -> fails both modes
            {"room": r_mixed, "claimed_by": "Gerald"},
            # S-104 has zero tasks -> vacuously true unless require_non_empty=True
        ],
    )

    vacuous = await dorm_db.all(
        pgd.select(Room)
        .every_join(Task, where=Task.claimed_by == "Bram")
        .order_by(Room.number.asc())
    )
    assert [r.number for r in vacuous] == ["S-102", "S-104"]

    strict = await dorm_db.all(
        pgd.select(Room)
        .every_join(Task, where=Task.claimed_by == "Bram", require_non_empty=True)
        .order_by(Room.number.asc())
    )
    assert [r.number for r in strict] == ["S-102"]
