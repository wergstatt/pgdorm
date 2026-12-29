"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.query import CycleClause, SearchClause
from pgdorm.testing import SqlBranchKind, TestDB
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _run_cov,
)
from tests.test_support.dorm import Dormitory, Guest, Region, Room

_SOB = SqlBranchKind.SET_OP_BRANCH
_REC = SqlBranchKind.RECURSIVE_CTE
_JM = SqlBranchKind.JOIN_MATCH
_CA = SqlBranchKind.CASE_ARM


async def test_subqueries_lateral_and_set_ops_soundness(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert(Dormitory).values([_dorm("D1"), _dorm("D2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("u1@savanna.org", country="PT", peanut_points=100),
                _guest("u2@savanna.org", peanut_points=10),
            ],
        )
        .returning(Guest.guest_id)
    )
    d_alias, r_alias = Dormitory.alias("d"), Room.alias("r")
    lat = pgd.lateral(
        pgd.select(r_alias)
        .columns(r_alias.number)
        .where(r_alias.dormitory_id == d_alias.dormitory_id)
        .order_by(r_alias.room_id.asc())
        .limit(1),
        alias="top_room",
    )
    await _run_cov(
        dorm_db,
        pgd.select(d_alias)
        .join_lateral(lat)
        .columns(d_alias.code, lat[r_alias.number])
        .order_by(d_alias.code.asc()),
        rows=[("D1", "101"), ("D2", None)],
        hits=((_JM, {"matched": True, "unmatched": True}),),
    )

    left_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 10)
    right_q = pgd.select(Guest).columns(Guest.email).where(Guest.country == "PT")
    await _run_cov(
        dorm_db,
        pgd.intersect(left_q, right_q),
        rows=[("u1@savanna.org",)],
        hits=((_SOB, {"matched": True, "left_only": True, "right_only": False}),),
    )
    await _run_cov(
        dorm_db,
        pgd.except_(left_q, right_q),
        rows=[("u2@savanna.org",)],
        hits=((_SOB, {"kept": True, "excluded": True}),),
    )


async def test_set_op_except_all_bag_semantics_soundness(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("b1@savanna.org", country="PT", peanut_points=10),
                _guest("b2@savanna.org", country="PT", peanut_points=80),
            ],
        )
        .returning(Guest.guest_id)
    )
    left_q = pgd.select(Guest).columns(Guest.country).where(Guest.country == "PT")
    right_q = pgd.select(Guest).columns(Guest.country).where(Guest.peanut_points >= 50)
    await _run_cov(
        dorm_db,
        left_q.except_all(right_q),
        rows=[("PT",)],
        hits=((_SOB, {"kept": True, "excluded": True}),),
    )
    assert await dorm_db.all(pgd.intersect_all(left_q, right_q)) == [("PT",)]


async def test_with_recursive_search_and_cycle_soundness(dorm_db: TestDB) -> None:
    r_root = await dorm_db.one(
        pgd.insert(Region).values(Region(code="R0", name="Root")).returning(Region)
    )

    def _build_tree() -> pgt.WithQuery[tuple[object, ...]]:
        tree = pgd.recursive_cte(
            "tree",
            base=pgd.select(Region)
            .columns(Region.region_id, Region.code)
            .where(Region.code == "R0"),
            step=lambda ref: (
                pgd.select(Region)
                .join_cte(ref, Region.parent_region_id, ref[Region.region_id])
                .columns(Region.region_id, Region.code)
            ),
            columns=("region_id", "code"),
            search=SearchClause(
                order=pgd.enums.SearchOrder.BREADTH, by=("region_id",), set_col="seq"
            ),
            cycle=CycleClause(columns=("region_id",), set_col="is_cycle", using_col="path"),
        )
        return pgd.with_(
            tree,
            query=pgd.select(tree).columns(
                tree[Region.region_id], tree[Region.code], tree.cycle_flag
            ),
        )

    await _run_cov(
        dorm_db,
        _build_tree(),
        count=1,
        hits=((_REC, {"base_step": True, "recursive_step": False, "cycle_detected": False}),),
    )
    r_child = await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="R1", name="Child", parent_region_id=r_root.region_id))
        .returning(Region)
    )
    await _run_cov(
        dorm_db,
        _build_tree(),
        count=2,
        hits=((_REC, {"base_step": True, "recursive_step": True, "cycle_detected": False}),),
    )
    await dorm_db.execute(
        pgd.update(Region)
        .set(parent_region_id=r_child.region_id)
        .where(Region.region_id == r_root.region_id)
    )
    q_cyc = await _run_cov(
        dorm_db,
        _build_tree(),
        hits=((_REC, {"base_step": True, "recursive_step": True, "cycle_detected": True}),),
    )
    assert any(r[2] is True for r in await dorm_db.all(_build_tree()))
    assert q_cyc.probe_errors == ()


async def test_with_recursive_step_joining_cte_schema_qualifies_cte_name(dorm_db: TestDB) -> None:
    r0 = await dorm_db.one(
        pgd.insert(Region).values(Region(code="SC0", name="Root")).returning(Region)
    )
    await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="SC1", name="Child", parent_region_id=r0.region_id))
        .returning(Region)
    )
    tree = pgd.recursive_cte(
        "sc_tree",
        base=pgd.select(Region).columns(Region.region_id, Region.code).where(Region.code == "SC0"),
        step=lambda ref: (
            pgd.select(Region)
            .join_cte(ref, Region.parent_region_id, ref[Region.region_id])
            .columns(Region.region_id, Region.code)
            .where(Region.code != "NEVER")
        ),
        columns=("region_id", "code"),
    )
    await _run_cov(
        dorm_db, pgd.with_(tree, query=pgd.select(tree).columns(tree[Region.code])), count=2
    )


async def test_with_recursive_cycle_step_probe_must_not_feed_cycle_rows(dorm_db: TestDB) -> None:
    r0 = await dorm_db.one(
        pgd.insert(Region).values(Region(code="CY0", name="Root")).returning(Region)
    )
    r1 = await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="CY1", name="Child", parent_region_id=r0.region_id))
        .returning(Region)
    )
    await dorm_db.execute(
        pgd.update(Region)
        .set(parent_region_id=r1.region_id)
        .where(Region.region_id == r0.region_id)
    )

    depth_zero = pgd.lit(0).alias("depth")
    tree = pgd.recursive_cte(
        "cyc_tree",
        base=pgd.select(Region).columns(Region.region_id, depth_zero).where(Region.code == "CY0"),
        step=lambda ref: (
            pgd.select(ref)
            .join(Region, on=Region.parent_region_id == ref[Region.region_id])
            .columns(
                Region.region_id,
                pgd.case((ref[depth_zero] >= 2, pgd.lit(99)), else_=ref[depth_zero] + 1).alias(
                    "depth"
                ),
            )
        ),
        columns=("region_id", "depth"),
        cycle=CycleClause(columns=("region_id",), set_col="is_cycle", using_col="path"),
    )
    stmt = pgd.with_(
        tree,
        query=pgd.select(tree).columns(tree[Region.region_id], tree[depth_zero], tree.cycle_flag),
    )
    await _run_cov(dorm_db, stmt, hits=((_CA, {"when[0]": False, "else": True}),))
    assert all(r[1] != 99 for r in await dorm_db.all(stmt))


async def test_set_op_union_all_limit_must_not_probe_unexecuted_right_arm(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("ua1@savanna.org", peanut_points=100),
                _guest("ua2@savanna.org", peanut_points=10),
            ],
        )
        .returning(Guest.guest_id)
    )
    left_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 50)
    right_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points < 50)
    await _run_cov(
        dorm_db,
        pgd.union_all(left_q, right_q).limit(
            1, allow_unordered=True, reason="verify short-circuit UNION ALL without ORDER BY"
        ),
        rows=[("ua1@savanna.org",)],
        hits=((_SOB, {"left_non_empty": True, "right_non_empty": False}),),
    )


async def test_left_join_on_case_must_not_evaluate_on_null_extended_rows(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert(Dormitory).values([_dorm("J1"), _dorm("J2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    on_expr = (Dormitory.dormitory_id == Room.dormitory_id) & pgd.case(
        (Room.floor > 0, pgd.lit(True)), else_=pgd.lit(False)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory).left_join(Room, on=on_expr).columns(Dormitory.code, Room.number),
        count=2,
        hits=((_CA, {"when[0]": True, "else": False}),),
    )


async def test_chained_left_join_then_right_join_must_not_falsify_left_join_unmatched(
    dorm_db: TestDB,
) -> None:
    reg_used, _ = await dorm_db.all(
        pgd.insert(Region)
        .values([Region(code="USED", name="Used"), Region(code="FREE", name="Free")])
        .returning(Region)
    )
    d1 = await dorm_db.one(
        pgd.insert(Dormitory).values(_dorm("C1", region_id=reg_used.region_id)).returning(Dormitory)
    )
    await dorm_db.one(pgd.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))
    q_chain = await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .left_join(Room)
        .join(Region, kind=pgd.enums.JoinKind.RIGHT)
        .columns(Dormitory.code, Room.number, Region.code),
        count=2,
    )
    assert _hits_by_outcome(q_chain, _JM, fragment_contains="LEFT JOIN") == {
        "matched": True,
        "unmatched": False,
    }
    assert _hits_by_outcome(q_chain, _JM, fragment_contains="RIGHT JOIN") == {
        "matched": True,
        "unmatched": True,
    }


async def test_correlated_subquery_referencing_outer_in_order_by(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert(Dormitory).values([_dorm("O1"), _dorm("O2")]).returning(Dormitory)
    )
    await dorm_db.one(pgd.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))
    d = Dormitory.alias("d")
    corr_scalar = pgd.subquery(
        pgd.select(Room)
        .columns(Room.number)
        .order_by(
            pgd.case((Room.dormitory_id == d.dormitory_id, pgd.lit(0)), else_=pgd.lit(1)).asc(),
            Room.room_id.asc(),
        )
        .limit(1)
    )
    q = await _run_cov(
        dorm_db,
        pgd.select(d).columns(d.code, corr_scalar).order_by(d.code.asc()),
        rows=[("O1", "101"), ("O2", "101")],
    )
    if q.branches:
        assert _hits_by_outcome(q, _CA) == {"when[0]": True, "else": True}
