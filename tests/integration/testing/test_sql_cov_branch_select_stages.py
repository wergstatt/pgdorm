"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import time

import pgdorm as pgd
from pgdorm.testing import SqlBranchKind, TestDB, create, inspect_coverage, sql_coverage
from tests.integration.testing._branch_helpers import (
    _guest,
    _hits_by_outcome,
    _single_query,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Region,
    Room,
    RoomAssignment,
)


async def test_select_6stage_limit_offset_distinct_on_bounds_stage6(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("hi@savanna.org", country="PT", peanut_points=100),
                _guest("lo@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    tier_case = pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("reg"))

    with sql_coverage() as cov_lim:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, tier_case)
            .order_by(Guest.peanut_points.desc())
            .limit(1)
        )
    assert [r[1] for r in rows] == ["vip"]
    q_lim = _single_query(cov_lim)
    assert q_lim.probe_errors == ()
    assert _hits_by_outcome(q_lim, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}

    with sql_coverage() as cov_off:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, tier_case)
            .order_by(Guest.peanut_points.desc())
            .offset(1, reason="verify stage-6 offset bounding")
        )
    assert [r[1] for r in rows] == ["reg"]
    q_off = _single_query(cov_off)
    assert q_off.probe_errors == ()
    assert _hits_by_outcome(q_off, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}

    with sql_coverage() as cov_don:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .distinct(Guest.country)
            .columns(Guest.country, tier_case)
            .order_by(Guest.country.asc(), Guest.peanut_points.desc())
        )
    assert rows == [("PT", "vip")]
    q_don = _single_query(cov_don)
    assert q_don.probe_errors == ()
    assert _hits_by_outcome(q_don, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_select_stage3_agg_filter_and_arg_guarding(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("f1@savanna.org", country="PT", peanut_points=10),
                _guest("f2@savanna.org", country="PT", peanut_points=100),
            ],
        ).returning(Guest.guest_id)
    )

    agg_expr = pgd.count(
        pgd.case((Guest.peanut_points >= 100, pgd.lit(1)), else_=pgd.lit(0))
    ).filter(Guest.peanut_points >= 50)
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.country, agg_expr)
            .group_by(Guest.country)
            .having(pgd.count() > 100)
        )
    assert rows == []
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.AGG_FILTER_PREDICATE) == {
        "true": True,
        "false": True,
    }
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}
    assert _hits_by_outcome(q, SqlBranchKind.HAVING_PREDICATE) == {"true": False, "false": True}


async def test_select_post_agg_case_must_respect_having(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("pt@savanna.org", country="PT", peanut_points=100),
                _guest("ke@savanna.org", country="KE", peanut_points=0),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(
                Guest.country,
                pgd.case((pgd.sum(Guest.peanut_points) > 50, pgd.lit("hi")), else_=pgd.lit("lo")),
            )
            .group_by(Guest.country)
            .having(pgd.sum(Guest.peanut_points) > 50)
        )
    assert rows == [("PT", "hi")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_select_post_agg_case_having_div_by_zero_guard(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("ptd@savanna.org", country="PT", peanut_points=100),
                _guest("ked@savanna.org", country="KE", peanut_points=0),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(
                Guest.country,
                pgd.case(
                    ((pgd.lit(100) / pgd.sum(Guest.peanut_points)) > 0, pgd.lit("pos")),
                    else_=pgd.lit("other"),
                ),
            )
            .group_by(Guest.country)
            .having(pgd.sum(Guest.peanut_points) > 0)
        )
    assert rows == [("PT", "pos")]
    q = _single_query(cov)
    assert q.probe_errors == ()


async def test_select_coalesce_wrapping_agg_with_row_level_case(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("ca1@savanna.org", country="PT", peanut_points=100),
                _guest("ca2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    expr = pgd.coalesce(
        pgd.sum(pgd.case((Guest.peanut_points > 50, pgd.lit(1)), else_=pgd.lit(0))),
        pgd.lit(0),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest).columns(Guest.country, expr).group_by(Guest.country)
        )
    assert rows == [("PT", 1)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


async def test_select_having_with_agg_filter_must_not_probe_error(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("hf1@savanna.org", country="PT", peanut_points=100),
                _guest("hf2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.country, pgd.count())
            .group_by(Guest.country)
            .having(pgd.count().filter(Guest.peanut_points > 50) > 0)
        )
    assert rows == [("PT", 2)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.AGG_FILTER_PREDICATE) == {
        "true": True,
        "false": True,
    }


async def test_select_window_case_must_respect_limit(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("w1@savanna.org", peanut_points=10),
                _guest("w2@savanna.org", peanut_points=20),
            ],
        ).returning(Guest.guest_id)
    )

    win_case = pgd.case(
        (pgd.row_number().over(order_by=[Guest.guest_id.asc()]) == 1, pgd.lit("first")),
        else_=pgd.lit("other"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, win_case)
            .order_by(Guest.guest_id.asc())
            .limit(1)
        )
    assert [r[1] for r in rows] == ["first"]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_select_distinct_with_order_by_must_not_probe_error(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("d1@savanna.org", country="KE", peanut_points=100),
                _guest("d2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .distinct()
            .columns(
                Guest.country,
                pgd.case((Guest.peanut_points > 50, pgd.lit("vip")), else_=pgd.lit("reg")),
            )
            .order_by(Guest.country.asc())
        )
    assert rows == [("KE", "vip"), ("PT", "reg")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


async def test_select_window_cte_and_case_branch_probe(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("q1@savanna.org", peanut_points=100),
                _guest("q2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    tier_expr = pgd.case((Guest.peanut_points > 50, pgd.lit("vip")), else_=pgd.lit("reg")).alias(
        "tier"
    )
    rn_expr = pgd.row_number().over(order_by=[Guest.peanut_points.desc()]).alias("rn")
    ranked = pgd.cte(
        "ranked",
        pgd.select(Guest).columns(
            Guest.guest_id,
            Guest.peanut_points,
            tier_expr,
            rn_expr,
        ),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.with_(
                ranked,
                query=pgd.select(ranked)
                .columns(ranked[Guest.guest_id], ranked[tier_expr])
                .where((ranked[rn_expr] == 1) & (ranked[Guest.peanut_points] >= 0)),
            )
        )
    assert [r[1] for r in rows] == ["vip"]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


async def test_select_order_by_case_under_limit_must_capture_all_sorted_rows(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("ob1@savanna.org", peanut_points=100),
                _guest("ob2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    sort_case = pgd.case((Guest.peanut_points >= 50, pgd.lit(1)), else_=pgd.lit(2))
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.email)
            .order_by(sort_case.asc(), Guest.guest_id.asc())
            .limit(1)
        )
    assert rows == [("ob1@savanna.org",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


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
    elapsed = time.monotonic() - t0

    assert rows == [("R-FULL",)]
    assert elapsed < 1.0, f"3-level nested EXISTS probe took too long: {elapsed:.3f}s"
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert q.covered_count > 0
    assert q.total_count >= 6
    covered_ids = {b.branch_id for b in q.covered_branches}
    where_clauses = [b for b in q.branches if b.kind is SqlBranchKind.WHERE_CLAUSE]
    for prefix in ("EXISTS (", "dormitory.region_id", "room.dormitory_id"):
        outcomes = {
            b.outcome: (b.branch_id in covered_ids)
            for b in where_clauses
            if b.sql_fragment.startswith(prefix)
        }
        assert outcomes == {"kept": True, "filtered_out": True}, (prefix, outcomes)
