import pytest

import pgdorm as pg


class DormWing(pg.Table, schema="public"):
    dorm_wing_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(unique=True)


class WingRoom(pg.Table, schema="public"):
    wing_room_id: pg.Col[int] = pg.pk(default=pg.identity())
    dorm_wing_id: pg.Col[int] = pg.fk(DormWing.dorm_wing_id, on_delete=pg.enums.OnDelete.CASCADE)
    code: pg.Col[str] = pg.col(unique=True)


class WingGuest(pg.Table, schema="public"):
    wing_guest_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(unique=True)


class WingStay(pg.Table, schema="public"):
    wing_stay_id: pg.Col[int] = pg.pk(default=pg.identity())
    wing_room_id: pg.Col[int] = pg.fk(WingRoom.wing_room_id, on_delete=pg.enums.OnDelete.RESTRICT)
    wing_guest_id: pg.Col[int | None] = pg.fk(
        WingGuest.wing_guest_id, on_delete=pg.enums.OnDelete.SET_NULL
    )
    checked_in: pg.Col[bool] = pg.col(default=True)


@pytest.mark.integration
async def test_semi_and_anti_join_execution_null_safety_and_explain(pg_db: pg.Pool) -> None:
    await pg_db.create_all(DormWing, WingRoom, WingGuest, WingStay)

    wing = await pg_db.one(pg.insert(DormWing).values(DormWing(name="North")).returning(DormWing))
    rooms = await pg_db.all(
        pg.insert_many(
            WingRoom,
            [
                WingRoom(dorm_wing_id=wing.dorm_wing_id, code="N-101"),
                WingRoom(dorm_wing_id=wing.dorm_wing_id, code="N-102"),
                WingRoom(dorm_wing_id=wing.dorm_wing_id, code="N-103"),
            ],
        ).returning(WingRoom)
    )
    guests = await pg_db.all(
        pg.insert_many(
            WingGuest,
            [
                WingGuest(name="Dumbo"),
                WingGuest(name="Babar"),
                WingGuest(name="Horton"),
            ],
        ).returning(WingGuest)
    )

    # Room N-101 has TWO stays (proves semi_join does not duplicate rows).
    # One stay has wing_guest_id=None (proves anti_join is NULL-safe unlike NOT IN).
    await pg_db.execute(
        pg.insert_many(
            WingStay,
            [
                WingStay(
                    wing_room_id=rooms[0].wing_room_id,
                    wing_guest_id=guests[0].wing_guest_id,
                    checked_in=True,
                ),
                WingStay(
                    wing_room_id=rooms[0].wing_room_id,
                    wing_guest_id=guests[1].wing_guest_id,
                    checked_in=False,
                ),
                WingStay(
                    wing_room_id=rooms[1].wing_room_id,
                    wing_guest_id=None,
                    checked_in=True,
                ),
            ],
        )
    )

    # 1. semi_join returns each matching room exactly once (no 2x duplication on N-101).
    occupied = await pg_db.all(
        pg.select(WingRoom)
        .semi_join(WingStay, where=WingStay.checked_in.is_true())
        .order_by(WingRoom.code.asc())
    )
    assert [r.code for r in occupied] == ["N-101", "N-102"]

    # 2. anti_join is strictly NULL-safe: Horton has no stays even though a NULL guest stay exists.
    unbooked_guests = await pg_db.all(
        pg.select(WingGuest).anti_join(WingStay).order_by(WingGuest.name.asc())
    )
    assert [g.name for g in unbooked_guests] == ["Horton"]

    # 3. Planner flattens EXISTS / NOT EXISTS into native join plans (zero correlated SubPlan).
    semi_plan = await pg_db.explain(pg.select(WingRoom).semi_join(WingStay))
    anti_plan = await pg_db.explain(pg.select(WingGuest).anti_join(WingStay))
    assert '"SubPlan"' not in semi_plan.raw_json
    assert '"SubPlan"' not in anti_plan.raw_json
    assert "Anti" in anti_plan.raw_json
