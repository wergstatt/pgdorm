"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pgdorm as pgd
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
    Region,
    Room,
)


async def test_subqueries_lateral_and_set_ops_soundness(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("D1"), _dorm("D2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("u1@savanna.org", country="PT", peanut_points=100),
                _guest("u2@savanna.org", country="KE", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    # LEFT JOIN LATERAL with correlated subquery -> D1 matched, D2 unmatched.
    d_alias = Dormitory.alias("d")
    r_alias = Room.alias("r")
    lat = pgd.lateral(
        pgd.select(r_alias)
        .columns(r_alias.number)
        .where(r_alias.dormitory_id == d_alias.dormitory_id)
        .order_by(r_alias.room_id.asc())
        .limit(1),
        alias="top_room",
    )
    with sql_coverage() as cov_lat:
        rows = await dorm_db.all(
            pgd.select(d_alias)
            .join_lateral(lat)
            .columns(d_alias.code, lat[r_alias.number])
            .order_by(d_alias.code.asc())
        )
    assert rows == [("D1", "101"), ("D2", None)]
    q_lat = _single_query(cov_lat)
    assert q_lat.probe_errors == ()
    assert _hits_by_outcome(q_lat, SqlBranchKind.JOIN_MATCH) == {
        "matched": True,
        "unmatched": True,
    }

    # INTERSECT: matched ('u1'), left_only ('u2'), right_only=False.
    left_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 10)
    right_q = pgd.select(Guest).columns(Guest.email).where(Guest.country == "PT")
    with sql_coverage() as cov_inter:
        rows = await dorm_db.all(pgd.intersect(left_q, right_q))
    assert rows == [("u1@savanna.org",)]
    q_inter = _single_query(cov_inter)
    assert q_inter.probe_errors == ()
    assert _hits_by_outcome(q_inter, SqlBranchKind.SET_OP_BRANCH) == {
        "matched": True,
        "left_only": True,
        "right_only": False,
    }

    # EXCEPT: kept ('u2') and excluded ('u1').
    with sql_coverage() as cov_exc:
        rows = await dorm_db.all(pgd.except_(left_q, right_q))
    assert rows == [("u2@savanna.org",)]
    q_exc = _single_query(cov_exc)
    assert q_exc.probe_errors == ()
    assert _hits_by_outcome(q_exc, SqlBranchKind.SET_OP_BRANCH) == {
        "kept": True,
        "excluded": True,
    }


async def test_set_op_except_all_bag_semantics_soundness(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("b1@savanna.org", country="PT", peanut_points=10),
                _guest("b2@savanna.org", country="PT", peanut_points=80),
            ],
        ).returning(Guest.guest_id)
    )
    left_q = pgd.select(Guest).columns(Guest.country).where(Guest.country == "PT")
    right_q = pgd.select(Guest).columns(Guest.country).where(Guest.peanut_points >= 50)
    stmt = left_q.except_all(right_q)

    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert rows == [("PT",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.SET_OP_BRANCH) == {
        "kept": True,
        "excluded": True,
    }

    rows_inter = await dorm_db.all(pgd.intersect_all(left_q, right_q))
    assert rows_inter == [("PT",)]


async def test_with_recursive_search_and_cycle_soundness(dorm_db: TestDB) -> None:
    r_root = await dorm_db.one(
        pgd.insert(Region).values(Region(code="R0", name="Root")).returning(Region)
    )

    from pgdorm.query import CycleClause, SearchClause

    def _build_tree_query() -> pgt.WithQuery[tuple[object, ...]]:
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

    # 1) Root only: base_step=True, recursive_step=False, cycle_detected=False.
    with sql_coverage() as cov_root:
        rows = await dorm_db.all(_build_tree_query())
    assert len(rows) == 1
    q_root = _single_query(cov_root)
    assert q_root.probe_errors == ()
    assert _hits_by_outcome(q_root, SqlBranchKind.RECURSIVE_CTE) == {
        "base_step": True,
        "recursive_step": False,
        "cycle_detected": False,
    }

    # 2) Acyclic 2-level tree: base_step=True, recursive_step=True, cycle_detected=False.
    r_child = await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="R1", name="Child", parent_region_id=r_root.region_id))
        .returning(Region)
    )
    with sql_coverage() as cov_acyc:
        rows = await dorm_db.all(_build_tree_query())
    assert len(rows) == 2
    q_acyc = _single_query(cov_acyc)
    assert q_acyc.probe_errors == ()
    assert _hits_by_outcome(q_acyc, SqlBranchKind.RECURSIVE_CTE) == {
        "base_step": True,
        "recursive_step": True,
        "cycle_detected": False,
    }

    # 3) Cycle (R0 -> R1 -> R0): base_step=True, recursive_step=True, cycle_detected=True.
    await dorm_db.execute(
        pgd.update(Region)
        .set(parent_region_id=r_child.region_id)
        .where(Region.region_id == r_root.region_id)
    )
    with sql_coverage() as cov_cyc:
        rows = await dorm_db.all(_build_tree_query())
    assert any(r[2] is True for r in rows)
    q_cyc = _single_query(cov_cyc)
    assert q_cyc.probe_errors == ()
    assert _hits_by_outcome(q_cyc, SqlBranchKind.RECURSIVE_CTE) == {
        "base_step": True,
        "recursive_step": True,
        "cycle_detected": True,
    }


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
    with sql_coverage() as cov:
        rows = await dorm_db.all(pgd.with_(tree, query=pgd.select(tree).columns(tree[Region.code])))
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()


async def test_with_recursive_cycle_step_probe_must_not_feed_cycle_rows(dorm_db: TestDB) -> None:
    r0 = await dorm_db.one(
        pgd.insert(Region).values(Region(code="CY0", name="Root")).returning(Region)
    )
    r1 = await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="CY1", name="Child", parent_region_id=r0.region_id))
        .returning(Region)
    )
    # Close cycle: CY0 -> CY1 -> CY0.
    await dorm_db.execute(
        pgd.update(Region)
        .set(parent_region_id=r1.region_id)
        .where(Region.region_id == r0.region_id)
    )

    # Working table progression in PostgreSQL:
    #   base:  (CY0, depth=0)
    #   step1: reads depth=0 -> emits (CY1, depth=1, is_cycle=false)
    #   step2: reads depth=1 -> emits (CY0, depth=2, is_cycle=true) -> STOPPED BY CYCLE!
    # Therefore `step` NEVER sees a row with `depth >= 2` in PostgreSQL!
    from pgdorm.query import CycleClause

    depth_zero = pgd.lit(0).alias("depth")
    tree = pgd.recursive_cte(
        "cyc_tree",
        base=pgd.select(Region).columns(Region.region_id, depth_zero).where(Region.code == "CY0"),
        step=lambda ref: (
            pgd.select(ref)
            .join(Region, on=Region.parent_region_id == ref[Region.region_id])
            .columns(
                Region.region_id,
                pgd.case(
                    (ref[depth_zero] >= 2, pgd.lit(99)),
                    else_=ref[depth_zero] + 1,
                ).alias("depth"),
            )
        ),
        columns=("region_id", "depth"),
        cycle=CycleClause(columns=("region_id",), set_col="is_cycle", using_col="path"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.with_(
                tree,
                query=pgd.select(tree).columns(
                    tree[Region.region_id], tree[depth_zero], tree.cycle_flag
                ),
            )
        )
    assert all(r[1] != 99 for r in rows)
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}


async def test_set_op_union_all_limit_must_not_probe_unexecuted_right_arm(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("ua1@savanna.org", peanut_points=100),
                _guest("ua2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    left_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 50)
    right_q = pgd.select(Guest).columns(Guest.email).where(Guest.peanut_points < 50)
    with sql_coverage() as cov:
        rows = await dorm_db.all(pgd.union_all(left_q, right_q).limit(1))
    assert rows == [("ua1@savanna.org",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.SET_OP_BRANCH) == {
        "left_non_empty": True,
        "right_non_empty": False,
    }


async def test_left_join_on_case_must_not_evaluate_on_null_extended_rows(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("J1"), _dorm("J2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )

    on_expr = (Dormitory.dormitory_id == Room.dormitory_id) & pgd.case(
        (Room.floor > 0, pgd.lit(True)),
        else_=pgd.lit(False),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Dormitory).left_join(Room, on=on_expr).columns(Dormitory.code, Room.number)
        )
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_chained_left_join_then_right_join_must_not_falsify_left_join_unmatched(
    dorm_db: TestDB,
) -> None:
    reg_used, _reg_unused = await dorm_db.all(
        pgd.insert_many(
            Region,
            [Region(code="USED", name="Used"), Region(code="FREE", name="Free")],
        ).returning(Region)
    )
    d1 = await dorm_db.one(
        pgd.insert(Dormitory).values(_dorm("C1", region_id=reg_used.region_id)).returning(Dormitory)
    )
    await dorm_db.one(pgd.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Dormitory)
            .left_join(Room)
            .join(Region, kind=pgd.enums.JoinKind.RIGHT)
            .columns(Dormitory.code, Room.number, Region.code)
        )
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.JOIN_MATCH, fragment_contains="LEFT JOIN") == {
        "matched": True,
        "unmatched": False,
    }
    assert _hits_by_outcome(q, SqlBranchKind.JOIN_MATCH, fragment_contains="RIGHT JOIN") == {
        "matched": True,
        "unmatched": True,
    }


async def test_correlated_subquery_referencing_outer_in_order_by_misclassified(
    dorm_db: TestDB,
) -> None:
    d1, _d2 = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("O1"), _dorm("O2")]).returning(Dormitory)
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
    with sql_coverage() as cov:
        rows = await dorm_db.all(pgd.select(d).columns(d.code, corr_scalar).order_by(d.code.asc()))
    assert rows == [("O1", "101"), ("O2", "101")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    if q.branches:
        assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}
