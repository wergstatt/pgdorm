"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import time

import pgdorm as pgd
from pgdorm.testing import SqlBranchKind, TestDB, create, inspect_coverage, sql_coverage
from tests.integration.testing._branch_helpers import (
    _guest,
    _hits_by_outcome,
    _run_cov,
    _single_query,
)
from tests.test_support.dorm import Dormitory, Guest, Region, Room, RoomAssignment

_CA = SqlBranchKind.CASE_ARM
_AF = SqlBranchKind.AGG_FILTER_PREDICATE
_HP = SqlBranchKind.HAVING_PREDICATE


async def _seed_hi_lo(
    db: TestDB, *, country_hi: str = "PT", country_lo: str = "PT", pts_lo: int = 10
) -> None:
    await db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("hi@savanna.org", country=country_hi, peanut_points=100),
                _guest("lo@savanna.org", country=country_lo, peanut_points=pts_lo),
            ],
        )
        .returning(Guest.guest_id)
    )


async def test_select_6stage_limit_offset_distinct_on_bounds_stage6(dorm_db: TestDB) -> None:
    await _seed_hi_lo(dorm_db)
    tier = pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("reg"))
    for stmt, expected_tiers, when0 in (
        (
            pgd.select(Guest)
            .columns(Guest.guest_id, tier)
            .order_by(Guest.peanut_points.desc())
            .limit(1),
            ["vip"],
            True,
        ),
        (
            pgd.select(Guest)
            .columns(Guest.guest_id, tier)
            .order_by(Guest.peanut_points.desc())
            .offset(1, reason="verify stage-6 offset bounding"),
            ["reg"],
            False,
        ),
        (
            pgd.select(Guest)
            .distinct(Guest.country)
            .columns(Guest.country, tier)
            .order_by(Guest.country.asc(), Guest.peanut_points.desc()),
            ["vip"],
            True,
        ),
    ):
        with sql_coverage() as cov:
            rows = await dorm_db.all(stmt)
        assert [r[1] for r in rows] == expected_tiers
        q = _single_query(cov)
        assert q.probe_errors == ()
        assert _hits_by_outcome(q, _CA) == {
            "when[0]": when0,
            "else": not when0,
        }


async def test_select_stage3_agg_filter_and_arg_guarding(dorm_db: TestDB) -> None:
    await _seed_hi_lo(dorm_db)
    agg = pgd.fn.count(pgd.case((Guest.peanut_points >= 100, pgd.lit(1)), else_=pgd.lit(0))).filter(
        Guest.peanut_points >= 50
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.country, agg)
        .group_by(Guest.country)
        .having(pgd.fn.count() > 100),
        rows=[],
        hits=(
            (_AF, {"true": True, "false": True}),
            (_CA, {"when[0]": True, "else": False}),
            (_HP, {"true": False, "false": True}),
        ),
    )


async def test_select_post_agg_case_having_and_div_by_zero_guard(dorm_db: TestDB) -> None:
    await _seed_hi_lo(dorm_db, country_hi="PT", country_lo="KE", pts_lo=0)
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(
            Guest.country,
            pgd.case((pgd.fn.sum(Guest.peanut_points) > 50, pgd.lit("hi")), else_=pgd.lit("lo")),
        )
        .group_by(Guest.country)
        .having(pgd.fn.sum(Guest.peanut_points) > 50),
        rows=[("PT", "hi")],
        hits=((_CA, {"when[0]": True, "else": False}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(
            Guest.country,
            pgd.case(
                ((pgd.lit(100) / pgd.fn.sum(Guest.peanut_points)) > 0, pgd.lit("pos")),
                else_=pgd.lit("other"),
            ),
        )
        .group_by(Guest.country)
        .having(pgd.fn.sum(Guest.peanut_points) > 0),
        rows=[("PT", "pos")],
    )


async def test_select_coalesce_agg_and_having_with_agg_filter(dorm_db: TestDB) -> None:
    await _seed_hi_lo(dorm_db)
    expr = pgd.fn.coalesce(
        pgd.fn.sum(pgd.case((Guest.peanut_points > 50, pgd.lit(1)), else_=pgd.lit(0))), pgd.lit(0)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).columns(Guest.country, expr).group_by(Guest.country),
        rows=[("PT", 1)],
        hits=((_CA, {"when[0]": True, "else": True}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.country, pgd.fn.count())
        .group_by(Guest.country)
        .having(pgd.fn.count().filter(Guest.peanut_points > 50) > 0),
        rows=[("PT", 2)],
        hits=((_AF, {"true": True, "false": True}),),
    )


async def test_select_window_distinct_cte_and_order_by_case(dorm_db: TestDB) -> None:
    await _seed_hi_lo(dorm_db, country_hi="KE", country_lo="PT")
    win_case = pgd.case(
        (pgd.fn.row_number().over(order_by=[Guest.guest_id.asc()]) == 1, pgd.lit("first")),
        else_=pgd.lit("other"),
    )
    with sql_coverage() as cov_w:
        rows_w = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, win_case)
            .order_by(Guest.guest_id.asc())
            .limit(1)
        )
    assert [r[1] for r in rows_w] == ["first"]
    qw = _single_query(cov_w)
    assert qw.probe_errors == ()
    assert _hits_by_outcome(qw, _CA) == {"when[0]": True, "else": False}

    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .distinct()
        .columns(
            Guest.country,
            pgd.case((Guest.peanut_points > 50, pgd.lit("vip")), else_=pgd.lit("reg")),
        )
        .order_by(Guest.country.asc()),
        rows=[("KE", "vip"), ("PT", "reg")],
        hits=((_CA, {"when[0]": True, "else": True}),),
    )

    tier_expr = pgd.case((Guest.peanut_points > 50, pgd.lit("vip")), else_=pgd.lit("reg")).alias(
        "tier"
    )
    rn_expr = pgd.fn.row_number().over(order_by=[Guest.peanut_points.desc()]).alias("rn")
    ranked = pgd.cte(
        "ranked", pgd.select(Guest).columns(Guest.guest_id, Guest.peanut_points, tier_expr, rn_expr)
    )
    with sql_coverage() as cov_c:
        rows_c = await dorm_db.all(
            pgd.with_(
                ranked,
                query=pgd.select(ranked)
                .columns(ranked[Guest.guest_id], ranked[tier_expr])
                .where((ranked[rn_expr] == 1) & (ranked[Guest.peanut_points] >= 0)),
            )
        )
    assert [r[1] for r in rows_c] == ["vip"]
    qc = _single_query(cov_c)
    assert qc.probe_errors == ()
    assert _hits_by_outcome(qc, _CA) == {"when[0]": True, "else": True}

    sort_case = pgd.case((Guest.peanut_points >= 50, pgd.lit(1)), else_=pgd.lit(2))
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.email)
        .order_by(sort_case.asc(), Guest.guest_id.asc())
        .limit(1),
        rows=[("hi@savanna.org",)],
        hits=((_CA, {"when[0]": True, "else": True}),),
    )


async def test_nested_correlated_exists_deduplicates_sql_coverage_probes_fast(
    dorm_db: TestDB,
) -> None:
    r_full = await create(dorm_db, Region, code="R-FULL", name="Full Region")
    d_full = await create(dorm_db, Dormitory, region_id=r_full.region_id, code="D-FULL")
    rm_full = await create(
        dorm_db, Room, dormitory_id=d_full.dormitory_id, number="101", out_of_service=False
    )
    await create(dorm_db, RoomAssignment, room_id=rm_full.room_id)
    r_no_assign = await create(dorm_db, Region, code="R-EMPTY", name="Unassigned Region")
    d_no_assign = await create(dorm_db, Dormitory, region_id=r_no_assign.region_id, code="D-EMPTY")
    await create(
        dorm_db, Room, dormitory_id=d_no_assign.dormitory_id, number="201", out_of_service=False
    )
    await create(dorm_db, Region, code="R-BARE", name="Bare Region")

    deep_exists = (
        pgd.select(Region)
        .columns(Region.code)
        .where(
            pgd.exists(
                pgd.select(Dormitory).where(
                    (Dormitory.region_id == Region.region_id)
                    & pgd.exists(
                        pgd.select(Room).where(
                            (Room.dormitory_id == Dormitory.dormitory_id)
                            & ~Room.out_of_service
                            & pgd.exists(
                                pgd.select(RoomAssignment).where(
                                    RoomAssignment.room_id == Room.room_id
                                )
                            )
                        )
                    )
                )
            )
            & (Region.code != "R-EXCLUDED")
        )
        .order_by(Region.code.asc())
    )
    cov_info = inspect_coverage(deep_exists)
    assert cov_info.probe_sql is not None
    assert len(cov_info.probe_sql) < 10_000
    assert "_cov_sq0" in cov_info.probe_sql

    t0 = time.monotonic()
    with sql_coverage() as cov:
        async with dorm_db.transaction(pgd.TxOptions(local_settings={"jit": "off"})) as tx:
            rows = await tx.all(deep_exists)
    assert rows == [("R-FULL",)]
    assert (time.monotonic() - t0) < 1.0
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert q.covered_count > 0
    assert q.total_count >= 6
    covered_ids = {b.branch_id for b in q.covered_branches}
    where_clauses = [b for b in q.branches if b.kind is SqlBranchKind.WHERE_CLAUSE]
    for prefix in ("EXISTS (", "dormitory.region_id", "room.dormitory_id"):
        assert {
            b.outcome: (b.branch_id in covered_ids)
            for b in where_clauses
            if b.sql_fragment.startswith(prefix)
        } == {"kept": True, "filtered_out": True}
