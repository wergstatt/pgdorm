"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

from datetime import date

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import SqlBranchKind, TestDB, sql_coverage
from tests.integration.testing._branch_helpers import (
    _booking,
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _run_cov,
    _single_query,
    _stage_guest,
)
from tests.test_support.dorm import Dormitory, Guest, Room, Species, StageGuestFeed
from tests.test_support.external_fk_fixtures import TempTreeNode

_MA = SqlBranchKind.MERGE_ARM
_CA = SqlBranchKind.CASE_ARM
_WP = SqlBranchKind.WHERE_PREDICATE


async def test_dml_merge_basic_matched_and_unmatched_arms(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("m_hit@savanna.org", peanut_points=10)).returning(Guest)
    )

    def _merge(rows: list[StageGuestFeed]) -> pgt.Executable[object]:
        return (
            pgd.merge(Guest)
            .using_rows(rows)
            .on(Guest.email)
            .when_matched_update(
                peanut_points=pgd.case(
                    (Guest.peanut_points >= 50, Guest.peanut_points + 10),
                    else_=Guest.peanut_points + 1,
                )
            )
            .when_not_matched_insert(by_name=True)
            .returning(pgd.fn.merge_action(), Guest.email)
        )

    await _run_cov(
        dorm_db,
        _merge([_stage_guest("m_hit@savanna.org", first_name="Hit", last_name="Row")]),
        rows=[("UPDATE", "m_hit@savanna.org")],
        hits=(
            (_MA, {"clause[0]:matched": True, "clause[1]:unmatched": False}),
            (_CA, {"when[0]": False, "else": True}),
        ),
    )
    await _run_cov(
        dorm_db,
        _merge(
            [
                _stage_guest(
                    "m_new@savanna.org", first_name="New", last_name="Row", species=Species.FOREST
                )
            ]
        ),
        rows=[("INSERT", "m_new@savanna.org")],
        hits=(
            (_MA, {"clause[0]:matched": False, "clause[1]:unmatched": True}),
            (_CA, {"when[0]": False, "else": False}),
        ),
    )


async def test_dml_merge_returning_do_nothing_and_post_update_values(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("mret@savanna.org", phone="555-OLD")).returning(Guest)
    )
    do_nothing_stmt = (
        pgd.merge(Guest)
        .using_rows(
            [
                _stage_guest(
                    "ghost@savanna.org", first_name="Ghost", last_name="Elephant", peanut_points=10
                )
            ]
        )
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points + 1)
        .when_not_matched_do_nothing()
        .returning(pgd.case((Guest.guest_id > 0, pgd.lit("has_id")), else_=pgd.lit("none")))
    )
    await _run_cov(
        dorm_db,
        do_nothing_stmt,
        rows=[],
        hits=(
            (_MA, {"clause[0]:matched": False, "clause[1]:unmatched": True}),
            (_CA, {"when[0]": False, "else": False}),
        ),
    )
    post_upd_stmt = (
        pgd.merge(Guest)
        .using_rows([_stage_guest("mret@savanna.org", first_name="Upd", last_name="Row")])
        .on(Guest.email)
        .when_matched_update(phone=pgd.lit("555-VIP"))
        .when_not_matched_do_nothing()
        .returning(pgd.case((Guest.phone == "555-VIP", pgd.lit("updated")), else_=pgd.lit("old")))
    )
    await _run_cov(
        dorm_db, post_upd_stmt, rows=[("updated",)], hits=((_CA, {"when[0]": True, "else": False}),)
    )


async def test_cte_lateral_shadowing_and_correlated_subquery_coverage(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("SH1"), _dorm("SH2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    guest = await dorm_db.one(pgd.insert(Guest).values(_guest("sh@savanna.org")).returning(Guest))
    from tests.test_support.dorm import Booking

    await dorm_db.one(
        pgd.insert(Booking)
        .values(
            _booking(
                d1.dormitory_id,
                guest.guest_id,
                "BK-SH-1",
                stay=pgd.types.Range(lower=date(2025, 7, 1), upper=date(2025, 7, 3)),
            )
        )
        .returning(Booking)
    )

    room_cte = pgd.cte("room", pgd.select(Room).columns(Room.dormitory_id, Room.floor))
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join_cte(room_cte, Dormitory.dormitory_id, "dormitory_id", kind=pgd.enums.JoinKind.LEFT)
        .columns(Dormitory.code, room_cte[Room.floor]),
        count=2,
        hits=((SqlBranchKind.JOIN_MATCH, {"matched": True, "unmatched": True}),),
    )

    null_floor = pgd.fn.nullif(Room.floor, 2).alias("floor")
    room_null_cte = pgd.cte(
        "room", pgd.select(Dormitory).left_join(Room).columns(Dormitory.dormitory_id, null_floor)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join_cte(room_null_cte, Dormitory.dormitory_id, "dormitory_id")
        .columns(Dormitory.code)
        .where(room_null_cte[null_floor] > 1),
        rows=[],
        hits=((_WP, {"true": False, "false": False, "unknown": True}),),
    )

    lat_room = pgd.lateral(
        pgd.select(Room)
        .columns(Room.dormitory_id, null_floor)
        .order_by(Room.room_id.asc())
        .limit(1),
        alias="room",
    )
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join_lateral(lat_room, kind=pgd.enums.LateralJoinKind.LEFT, on=lat_room[null_floor] > 1)
        .columns(Dormitory.code),
        hits=((SqlBranchKind.JOIN_PREDICATE, {"true": False, "false": False, "unknown": True}),),
    )
    q_upd = await _run_cov(
        dorm_db,
        pgd.update(Dormitory)
        .from_(room_null_cte)
        .set(name="Updated")
        .where(
            (Dormitory.dormitory_id == room_null_cte[Dormitory.dormitory_id])
            & (room_null_cte[null_floor] > 1)
        )
        .returning(Dormitory.code),
    )
    assert _hits_by_outcome(q_upd, _WP, fragment_contains="room.floor") == {
        "true": False,
        "false": False,
        "unknown": True,
    }

    g_cte = pgd.cte("guest_ids", pgd.select(Guest).columns(Guest.guest_id, Guest.email))
    await _run_cov(
        dorm_db,
        pgd.select(g_cte)
        .columns(g_cte[Guest.email])
        .where(
            pgd.exists(pgd.select(Booking).where(Booking.primary_guest_id == g_cte[Guest.guest_id]))
        ),
        rows=[("sh@savanna.org",)],
    )
    lat_g = pgd.lateral(
        pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()).limit(1),
        alias="lat_g",
    )
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join_lateral(lat_g, kind=pgd.enums.LateralJoinKind.LEFT)
        .columns(Dormitory.code)
        .where(
            pgd.exists(pgd.select(Booking).where(Booking.primary_guest_id == lat_g[Guest.guest_id]))
        ),
        count=2,
    )


async def test_merge_not_matched_by_source_and_conditional_fallthrough_live(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("keep@savanna.org", peanut_points=10),
                _guest("upd@savanna.org", peanut_points=20),
                _guest("stale-del@savanna.org"),
                _guest("stale-upd@savanna.org", peanut_points=5),
            ],
        )
    )
    feed = [
        _stage_guest("keep@savanna.org", first_name="Keep", last_name="Zero"),
        _stage_guest("upd@savanna.org", first_name="Upd", last_name="Pos", peanut_points=99),
        _stage_guest("new@savanna.org", first_name="New", last_name="Guest", peanut_points=7),
    ]
    stmt = (
        pgd.merge(Guest)
        .using_rows(feed)
        .on(Guest.email)
        .when_matched_update(
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
            where=StageGuestFeed.peanut_points > 0,
        )
        .when_not_matched_insert(by_name=True)
        .when_not_matched_by_source_delete(where=Guest.peanut_points == 0)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pgd.lit(1)), where=Guest.peanut_points > 10
        )
        .returning(pgd.fn.merge_action(), Guest.email, Guest.peanut_points)
    )
    with sql_coverage() as cov:
        results = await dorm_db.all(stmt)
    assert {e: (a, p) for a, e, p in results} == {
        "upd@savanna.org": ("UPDATE", 99),
        "new@savanna.org": ("INSERT", 7),
        "stale-del@savanna.org": ("DELETE", 0),
    }
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, _MA) == {
        "clause[0]:matched": True,
        "clause[1]:unmatched": True,
        "clause[2]:not_matched_by_source": True,
        "clause[3]:not_matched_by_source": False,
        "matched_fallthrough": True,
        "not_matched_by_source_fallthrough": True,
    }


async def test_cte_not_null_and_self_join_alias_dml_reach_full_sql_branch_coverage(
    pg_db: TestDB,
) -> None:
    seed_rows = [
        TempTreeNode(node_id=1, parent_id=1),
        TempTreeNode(node_id=2, parent_id=1),
        TempTreeNode(node_id=3, parent_id=2),
    ]
    gp_cte = pgd.cte(
        "gp", pgd.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_cte = pgd.with_(
        gp_cte,
        query=pgd.update(TempTreeNode)
        .from_(gp_cte)
        .set(parent_id=gp_cte[TempTreeNode.parent_id])
        .where(
            (TempTreeNode.parent_id == gp_cte[TempTreeNode.node_id])
            & (gp_cte[TempTreeNode.parent_id] != TempTreeNode.parent_id)
        )
        .returning(TempTreeNode.node_id, TempTreeNode.parent_id),
    )
    async with pg_db.transaction() as tx:
        await tx.stage(TempTreeNode, seed_rows)
        with sql_coverage() as cov_cte:
            assert await tx.all(stmt_cte) == [(3, 1)]
            assert await tx.all(stmt_cte) == []
    q_cte = _single_query(cov_cte)
    assert q_cte.probe_errors == ()
    assert not any(b.outcome == "unknown" for b in q_cte.branches)
    assert q_cte.total_count > 0
    assert q_cte.covered_count == q_cte.total_count

    gp = TempTreeNode.alias("gp")
    stmt_upd = (
        pgd.update(TempTreeNode)
        .from_(gp)
        .set(parent_id=gp.parent_id)
        .where((TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id))
        .returning(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_del = (
        pgd.delete(TempTreeNode)
        .using(gp)
        .where((TempTreeNode.parent_id == gp.node_id) & (TempTreeNode.node_id != gp.node_id))
        .returning(TempTreeNode.node_id)
    )
    async with pg_db.transaction() as tx:
        await tx.stage(TempTreeNode, seed_rows)
        with sql_coverage() as cov_alias:
            assert await tx.all(stmt_upd) == [(3, 1)]
            assert await tx.all(stmt_upd) == []
            assert sorted(r[0] for r in await tx.all(stmt_del)) == [2, 3]
            assert await tx.all(stmt_del) == []
    for q_alias in cov_alias.report().queries:
        assert q_alias.probe_errors == ()
        assert not any(b.outcome == "unknown" for b in q_alias.branches)
        assert q_alias.total_count > 0
        assert q_alias.covered_count == q_alias.total_count
