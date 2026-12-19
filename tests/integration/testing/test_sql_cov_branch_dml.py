"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from pgdorm.testing import SqlBranchKind, TestDB, sql_coverage
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _single_query,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Room,
    Species,
    StageGuestFeed,
)
from tests.test_support.factories import create_dorm_schema


async def test_dml_insert_on_conflict_do_update_where_and_intra_batch_dups(
    dorm_db: TestDB,
) -> None:
    def _upsert_one(email: str, points: int) -> pgt.Executable[object]:
        return (
            pg.insert(Guest)
            .values(_guest(email, peanut_points=points))
            .on_conflict_do_update(
                Guest.email,
                where=Guest.peanut_points < pg.excluded(Guest.peanut_points),
                peanut_points=pg.case(
                    (pg.excluded(Guest.peanut_points) >= 100, pg.lit(100)),
                    else_=pg.excluded(Guest.peanut_points),
                ),
            )
            .returning(Guest.peanut_points)
        )

    # 1) Fresh insert: `inserted=True`, DO UPDATE WHERE & SET CASE never evaluated!
    with sql_coverage() as cov_ins:
        res = await dorm_db.all(_upsert_one("oc@savanna.org", 50))
    assert res == [(50,)]
    q_ins = _single_query(cov_ins)
    assert q_ins.probe_errors == ()
    assert _hits_by_outcome(q_ins, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": True,
        "conflict_updated": False,
        "conflict_skipped": False,
    }
    # Single-atom DO UPDATE WHERE is deduplicated into ON_CONFLICT_OUTCOME.
    assert _hits_by_outcome(q_ins, SqlBranchKind.WHERE_PREDICATE) == {}
    assert _hits_by_outcome(q_ins, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": False}

    # 2) Conflict failing WHERE (30 < 50 is FALSE): `conflict_skipped=True`, SET CASE NOT hit!
    with sql_coverage() as cov_skip:
        res = await dorm_db.all(_upsert_one("oc@savanna.org", 30))
    assert res == []
    q_skip = _single_query(cov_skip)
    assert q_skip.probe_errors == ()
    assert _hits_by_outcome(q_skip, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": False,
        "conflict_updated": False,
        "conflict_skipped": True,
    }
    assert _hits_by_outcome(q_skip, SqlBranchKind.WHERE_PREDICATE) == {}
    assert _hits_by_outcome(q_skip, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": False}

    # 3) Conflict passing WHERE (80 > 50): `conflict_updated=True`, SET CASE hits `else` only!
    with sql_coverage() as cov_upd:
        res = await dorm_db.all(_upsert_one("oc@savanna.org", 80))
    assert res == [(80,)]
    q_upd = _single_query(cov_upd)
    assert q_upd.probe_errors == ()
    assert _hits_by_outcome(q_upd, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": False,
        "conflict_updated": True,
        "conflict_skipped": False,
    }
    assert _hits_by_outcome(q_upd, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}

    # 4) `insert_many` with intra-batch duplicate keys: row 1 inserts, row 2 conflicts!
    with sql_coverage() as cov_dup:
        res = await dorm_db.all(
            pg.insert_many(
                Guest,
                [
                    _guest("dup@savanna.org", peanut_points=1),
                    _guest("dup@savanna.org", peanut_points=2),
                ],
            )
            .on_conflict_do_nothing(Guest.email)
            .returning(Guest.email)
        )
    assert res == [("dup@savanna.org",)]
    q_dup = _single_query(cov_dup)
    assert q_dup.probe_errors == ()
    assert _hits_by_outcome(q_dup, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": True,
        "conflicted": True,
    }


async def test_dml_on_conflict_where_excluded_not_null_must_not_emit_unknown(
    dorm_db: TestDB,
) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("exnn@savanna.org", peanut_points=10)).returning(Guest)
    )

    with sql_coverage() as cov:
        await dorm_db.all(
            pg.insert(Guest)
            .values(_guest("exnn@savanna.org", peanut_points=50))
            .on_conflict_do_update(
                Guest.email,
                where=Guest.peanut_points < pg.excluded(Guest.peanut_points),
                peanut_points=pg.excluded(Guest.peanut_points),
            )
            .returning(Guest.peanut_points)
        )
    q = _single_query(cov)
    assert q.probe_errors == ()
    where_hits = _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE)
    assert "unknown" not in where_hits


async def test_dml_insert_many_null_keys_distinct(pg_db: TestDB) -> None:
    await create_dorm_schema(pg_db)

    idx_distinct = pgm.CreateIndex(
        table="guest",
        index=pgm.IndexSnapshot(
            name="uq_guest_phone_distinct",
            columns=("phone",),
            unique=True,
            nulls_not_distinct=False,
        ),
    )
    plan_d = pgm.compile_plan((idx_distinct,), schema="desk", title="add_phone_uq_distinct")
    for step in plan_d.steps:
        await pgm.execute_step(pg_db, step)

    with sql_coverage() as cov_d:
        res = await pg_db.all(
            pg.insert_many(
                Guest,
                [_guest("n1@savanna.org", phone=None), _guest("n2@savanna.org", phone=None)],
            )
            .on_conflict_do_nothing(Guest.phone)
            .returning(Guest.email)
        )
    assert len(res) == 2
    q_d = _single_query(cov_d)
    assert q_d.probe_errors == ()
    assert _hits_by_outcome(q_d, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": True,
        "conflicted": False,
    }


async def test_dml_insert_many_null_keys_nulls_not_distinct_conflict(pg_db: TestDB) -> None:
    await create_dorm_schema(pg_db)

    idx_nnd = pgm.CreateIndex(
        table="guest",
        index=pgm.IndexSnapshot(
            name="uq_guest_phone_nnd",
            columns=("phone",),
            unique=True,
            nulls_not_distinct=True,
        ),
    )
    plan_nnd = pgm.compile_plan((idx_nnd,), schema="desk", title="add_phone_uq_nnd")
    for step in plan_nnd.steps:
        await pgm.execute_step(pg_db, step)

    with sql_coverage() as cov_nnd:
        res = await pg_db.all(
            pg.insert_many(
                Guest,
                [_guest("nnd1@savanna.org", phone=None), _guest("nnd2@savanna.org", phone=None)],
            )
            .on_conflict_do_nothing(Guest.phone)
            .returning(Guest.email)
        )
    assert len(res) == 1
    q_nnd = _single_query(cov_nnd)
    assert q_nnd.probe_errors == ()
    assert _hits_by_outcome(q_nnd, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
        "inserted": True,
        "conflicted": True,
    }


async def test_dml_insert_from_select_targetless_on_conflict_do_nothing(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("existing@savanna.org")).returning(Guest.guest_id)
    )

    src = pg.select(StageGuestFeed).columns(
        StageGuestFeed.email,
        StageGuestFeed.first_name,
        StageGuestFeed.last_name,
        StageGuestFeed.species_type_id,
        StageGuestFeed.country,
        StageGuestFeed.loyalty_tier_type_id,
        StageGuestFeed.peanut_points,
        StageGuestFeed.marketing_opt_in,
    )
    ins_from_sel = (
        pg.insert(Guest)
        .from_select(
            src,
            columns=(
                Guest.email,
                Guest.first_name,
                Guest.last_name,
                Guest.species_type_id,
                Guest.country,
                Guest.loyalty_tier_type_id,
                Guest.peanut_points,
                Guest.marketing_opt_in,
            ),
        )
        .on_conflict_do_nothing()
    )

    async with dorm_db.transaction() as tx:
        await tx.stage(StageGuestFeed, [])
        with sql_coverage() as cov_empty:
            await tx.execute(ins_from_sel)
        q_empty = _single_query(cov_empty)
        assert q_empty.probe_errors == ()
        assert _hits_by_outcome(q_empty, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
            "inserted": False,
            "conflicted": False,
        }

        await tx.all(
            pg.insert_many(
                StageGuestFeed,
                [
                    StageGuestFeed(
                        email="existing@savanna.org",
                        first_name="A",
                        last_name="B",
                        species_type_id=Species.SAVANNA,
                    ),
                    StageGuestFeed(
                        email="brandnew@savanna.org",
                        first_name="C",
                        last_name="D",
                        species_type_id=Species.FOREST,
                    ),
                ],
            ).returning(StageGuestFeed.email)
        )
        with sql_coverage() as cov_mixed:
            await tx.execute(ins_from_sel)
        q_mixed = _single_query(cov_mixed)
        assert q_mixed.probe_errors == ()
        assert _hits_by_outcome(q_mixed, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
            "inserted": True,
            "conflicted": True,
        }

        with sql_coverage() as cov_all_dup:
            await tx.execute(ins_from_sel)
        q_all_dup = _single_query(cov_all_dup)
        assert q_all_dup.probe_errors == ()
        assert _hits_by_outcome(q_all_dup, SqlBranchKind.ON_CONFLICT_OUTCOME) == {
            "inserted": False,
            "conflicted": True,
        }


async def test_dml_update_from_where_and_delete_using_where(dorm_db: TestDB) -> None:
    d1, d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("U1"), _dorm("U2")]).returning(Dormitory)
    )
    await dorm_db.all(
        pg.insert_many(
            Room,
            [_room(d1.dormitory_id, "101", floor=1), _room(d2.dormitory_id, "201", floor=2)],
        ).returning(Room.room_id)
    )

    with sql_coverage() as cov_upd:
        updated = await dorm_db.all(
            pg.update(Room)
            .from_(Dormitory)
            .set(
                max_weight_kg=pg.case(
                    (Room.floor >= 2, pg.lit(9_000)),
                    else_=pg.lit(5_000),
                )
            )
            .where((Room.dormitory_id == Dormitory.dormitory_id) & (Dormitory.code == "U1"))
            .returning(Room.number, Room.max_weight_kg)
        )
    assert updated == [("101", 5_000)]
    q_upd = _single_query(cov_upd)
    assert q_upd.probe_errors == ()
    assert _hits_by_outcome(q_upd, SqlBranchKind.DML_MATCH) == {
        "non_zero_rows": True,
        "zero_rows": False,
    }
    assert _hits_by_outcome(q_upd, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}

    with sql_coverage() as cov_del0:
        deleted0 = await dorm_db.all(
            pg.delete(Room)
            .using(Dormitory)
            .where((Room.dormitory_id == Dormitory.dormitory_id) & (Dormitory.code == "NOPE"))
            .returning(Room.number)
        )
    assert deleted0 == []
    q_del0 = _single_query(cov_del0)
    assert q_del0.probe_errors == ()
    assert _hits_by_outcome(q_del0, SqlBranchKind.DML_MATCH) == {
        "non_zero_rows": False,
        "zero_rows": True,
    }

    with sql_coverage() as cov_del1:
        deleted1 = await dorm_db.all(
            pg.delete(Room)
            .using(Dormitory)
            .where((Room.dormitory_id == Dormitory.dormitory_id) & (Dormitory.code == "U2"))
            .returning(Room.number)
        )
    assert deleted1 == [("201",)]
    q_del1 = _single_query(cov_del1)
    assert q_del1.probe_errors == ()
    assert _hits_by_outcome(q_del1, SqlBranchKind.DML_MATCH) == {
        "non_zero_rows": True,
        "zero_rows": False,
    }


async def test_dml_update_returning_case_must_observe_post_update_values(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("ret@savanna.org", peanut_points=10)).returning(Guest)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.update(Guest)
            .set(peanut_points=100)
            .where(Guest.email == "ret@savanna.org")
            .returning(pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("reg")))
        )
    assert rows == [("vip",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_dml_insert_returning_case_tracks_branches(dorm_db: TestDB) -> None:
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.insert(Guest)
            .values(_guest("insret@savanna.org", peanut_points=100))
            .returning(pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("reg")))
        )
    assert rows == [("vip",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}
