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


@pytest.mark.integration
async def test_has_predicate_all_positions_explain_and_or_precedence(dorm_db: pgd.Pool) -> None:
    from tests.test_support.dorm import Region
    from tests.test_support.rbac_fixtures import MembershipWindow, Workspace

    r_west = await create(dorm_db, Region, code="W1", name="West")
    r_east = await create(dorm_db, Region, code="E1", name="East")
    d_heavy = await create(dorm_db, Dormitory, region=r_west, code="HEAVY", city="Lisbon")
    d_light = await create(dorm_db, Dormitory, region=r_east, code="LIGHT", city="Porto")
    d_empty = await create(dorm_db, Dormitory, region=r_east, code="EMPTY", city="Faro")

    await make_factory(Room).create_many(
        dorm_db,
        [
            {"dormitory": d_heavy, "number": "H-1", "max_weight_kg": 9000, "out_of_service": True},
            {"dormitory": d_light, "number": "L-1", "max_weight_kg": 2000, "out_of_service": False},
        ],
    )

    # 1. Inside OR
    or_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .where(
            pgd.has(Dormitory, Room, where=Room.max_weight_kg >= 8000) | (Dormitory.code == "EMPTY")
        )
        .order_by(Dormitory.code.asc())
    )
    assert [d.code for d in or_rows] == ["EMPTY", "HEAVY"]

    # 2. Negated (~has emits NOT EXISTS, not NOT (EXISTS ...))
    q_neg = pgd.select(Dormitory).where(~pgd.has(Dormitory, Room)).order_by(Dormitory.code.asc())
    neg_sql = pgd.compile(q_neg).sql
    assert "NOT EXISTS (" in neg_sql
    assert "NOT (EXISTS" not in neg_sql
    assert [d.code for d in await dorm_db.all(q_neg)] == ["EMPTY"]
    assert "EXISTS (" in pgd.compile(pgd.select(Dormitory).where(~~pgd.has(Dormitory, Room))).sql

    # 3. Over two levels
    two_lvl = await dorm_db.all(
        pgd.select(Region)
        .where(
            pgd.has(
                Region,
                Dormitory,
                where=pgd.has(Dormitory, Room, where=Room.out_of_service.is_true()),
            )
        )
        .order_by(Region.code.asc())
    )
    assert [r.code for r in two_lvl] == ["W1"]

    # 4. As a projected column
    col_rows = await dorm_db.all(
        pgd.select(Dormitory)
        .columns(Dormitory.code, pgd.has(Dormitory, Room).alias("has_rooms"))
        .order_by(Dormitory.code.asc())
    )
    assert col_rows == [("EMPTY", False), ("HEAVY", True), ("LIGHT", True)]

    # 5. Inside UPDATE ... WHERE has(...)
    updated = await dorm_db.all(
        pgd.update(Dormitory)
        .set(Dormitory.city.to("Flagged"))
        .where(pgd.has(Dormitory, Room, where=Room.max_weight_kg >= 8000))
        .returning(Dormitory.code, Dormitory.city)
    )
    assert updated == [("HEAVY", "Flagged")]

    # 6. OR precedence inside semi_join / anti_join / every_join does not bleed across parents
    or_pred = (Room.number == "H-1") | (Room.number == "NOPE")
    semi_or = await dorm_db.all(
        pgd.select(Dormitory).semi_join(Room, where=or_pred).order_by(Dormitory.code.asc())
    )
    anti_or = await dorm_db.all(
        pgd.select(Dormitory).anti_join(Room, where=or_pred).order_by(Dormitory.code.asc())
    )
    every_or = await dorm_db.all(
        pgd.select(Dormitory).every_join(Room, where=or_pred).order_by(Dormitory.code.asc())
    )
    assert [d.code for d in semi_or] == ["HEAVY"]
    assert [d.code for d in anti_or] == ["EMPTY", "LIGHT"]
    assert [d.code for d in every_or] == ["EMPTY", "HEAVY"]

    # 7. Native planner join (no SubPlan) for has() / ~has()
    anti_plan = await dorm_db.explain(q_neg)
    assert '"SubPlan"' not in anti_plan.raw_json
    assert "Anti" in anti_plan.raw_json

    # 8. Unindexed FK lint applies to has() in select, OR, columns, update, and delete
    for stmt in (
        pgd.select(Workspace).where(pgd.has(Workspace, MembershipWindow)),
        pgd.select(Workspace).where(
            pgd.has(Workspace, MembershipWindow) | (Workspace.workspace_id == 1)
        ),
        pgd.select(Workspace).columns(Workspace.workspace_id, pgd.has(Workspace, MembershipWindow)),
        pgd.update(Workspace)
        .set(Workspace.slug.to("x"))
        .where(pgd.has(Workspace, MembershipWindow)),
        pgd.delete(Workspace).where(pgd.has(Workspace, MembershipWindow)),
    ):
        with pytest.raises(pgd.errors.JoinLintError, match="unindexed FK"):
            pgd.compile(stmt)
        assert "EXISTS (" in pgd.compile(stmt.allow_seq_scan(reason="verified test")).sql

    # 9. Input validation on has()
    with pytest.raises(TypeError, match="parent Table"):
        pgd.has("bad", Room)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="child Table"):
        pgd.has(Dormitory, "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Table\.alias"):
        pgd.has(Region, Region)

    # 10. SQL coverage probe executes cleanly for has(), nested has(), STI, and every_join()
    from pgdorm.testing import SqlCoverageConfig, SqlCoverageRecorder

    rec = SqlCoverageRecorder(SqlCoverageConfig(sources=(__file__,)))
    with rec:
        await dorm_db.all(
            pgd.select(Dormitory).where(pgd.has(Dormitory, Room, where=Room.max_weight_kg >= 8000))
        )
        await dorm_db.all(
            pgd.select(Region).where(
                pgd.has(
                    Region,
                    Dormitory,
                    where=pgd.has(Dormitory, Room, where=Room.out_of_service.is_true()),
                )
            )
        )
        await dorm_db.all(pgd.select(Room).where(pgd.has(Room, CleaningTask)))
        await dorm_db.all(pgd.select(Dormitory).every_join(Room, where=Room.max_weight_kg >= 8000))
    assert rec.report().total_branches > 0
    assert (d_heavy.code, d_light.code, d_empty.code) == ("HEAVY", "LIGHT", "EMPTY")
