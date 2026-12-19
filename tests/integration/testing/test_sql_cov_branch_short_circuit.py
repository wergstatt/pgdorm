"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pgdorm as pg
from pgdorm.testing import SqlBranchKind, TestDB, sql_coverage
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _single_query,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Room,
    RoomCategory,
)


async def test_short_circuit_where_and_or_div_by_zero(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("zero@savanna.org", peanut_points=0)).returning(Guest)
    )

    with sql_coverage() as cov_and:
        rows = await dorm_db.all(
            pg.select(Guest).where(
                (Guest.peanut_points != 0) & ((pg.lit(100) / Guest.peanut_points) > 5)
            )
        )
    assert rows == []
    q_and = _single_query(cov_and)
    assert q_and.probe_errors == ()
    assert _hits_by_outcome(q_and, SqlBranchKind.WHERE_CLAUSE) == {
        "kept": False,
        "filtered_out": True,
    }
    assert _hits_by_outcome(q_and, SqlBranchKind.WHERE_PREDICATE, fragment_contains="/") == {
        "true": False,
        "false": False,
    }

    with sql_coverage() as cov_or:
        rows = await dorm_db.all(
            pg.select(Guest).where(
                (Guest.peanut_points == 0) | ((pg.lit(100) / Guest.peanut_points) > 5)
            )
        )
    assert len(rows) == 1
    q_or = _single_query(cov_or)
    assert q_or.probe_errors == ()
    assert _hits_by_outcome(q_or, SqlBranchKind.WHERE_CLAUSE) == {
        "kept": True,
        "filtered_out": False,
    }
    assert _hits_by_outcome(q_or, SqlBranchKind.WHERE_PREDICATE, fragment_contains="/") == {
        "true": False,
        "false": False,
    }


async def test_short_circuit_case_coalesce_nullif_div_by_zero(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest)
        .values(_guest("zero2@savanna.org", phone="555-0001", peanut_points=0))
        .returning(Guest)
    )

    # CASE WHEN denom = 0 THEN 0 ELSE total / denom END (plus nested CASE inside ELSE).
    nested_case = pg.case(
        (Guest.peanut_points == 0, pg.lit(0)),
        else_=pg.case(
            ((pg.lit(100) / Guest.peanut_points) > 5, pg.lit(1)),
            else_=pg.lit(2),
        ),
    )
    with sql_coverage() as cov_case:
        rows = await dorm_db.all(pg.select(Guest).columns(nested_case))
    assert rows == [(0,)]
    q_case = _single_query(cov_case)
    assert q_case.probe_errors == ()
    covered_case = [b.outcome for b in q_case.covered_branches if b.kind == SqlBranchKind.CASE_ARM]
    missed_case = [b.outcome for b in q_case.missed_branches if b.kind == SqlBranchKind.CASE_ARM]
    assert covered_case == ["when[0]"]
    assert missed_case == ["else", "when[0]", "else"]

    # COALESCE(non_null_expr, 1 / denom) must short-circuit and never divide by zero.
    with sql_coverage() as cov_coal:
        rows = await dorm_db.all(
            pg.select(Guest).columns(
                pg.coalesce(Guest.guest_id, pg.lit(100) / Guest.peanut_points),
                pg.coalesce(Guest.phone, (pg.lit(100) / Guest.peanut_points).cast("text")),
            )
        )
    assert len(rows) == 1
    q_coal = _single_query(cov_coal)
    assert q_coal.probe_errors == ()
    assert _hits_by_outcome(q_coal, SqlBranchKind.COALESCE_ARG, fragment_contains="guest_id") == {
        "arg[0]": True,
    }
    assert _hits_by_outcome(q_coal, SqlBranchKind.COALESCE_ARG, fragment_contains="phone") == {
        "arg[0]": True,
    }
    assert all(
        b.outcome != "arg[1]"
        for b in q_coal.covered_branches
        if b.kind == SqlBranchKind.COALESCE_ARG
    )

    # NULLIF(a, b): equal when peanut_points == 0; not_equal when phone != 'other'.
    with sql_coverage() as cov_nullif:
        rows = await dorm_db.all(
            pg.select(Guest).columns(
                pg.nullif(Guest.peanut_points, 0),
                pg.nullif(Guest.phone, "other"),
            )
        )
    assert rows == [(None, "555-0001")]
    q_nullif = _single_query(cov_nullif)
    assert q_nullif.probe_errors == ()
    assert _hits_by_outcome(
        q_nullif, SqlBranchKind.NULLIF_OUTCOME, fragment_contains="peanut_points"
    ) == {"equal": True, "not_equal": False}
    assert _hits_by_outcome(q_nullif, SqlBranchKind.NULLIF_OUTCOME, fragment_contains="phone") == {
        "equal": False,
        "not_equal": True,
    }


async def test_short_circuit_and_inside_case_condition_div_by_zero(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest)
        .values(_guest("cc1@savanna.org", phone=None, peanut_points=0))
        .returning(Guest)
    )

    div_case = pg.case(
        (
            (Guest.peanut_points != 0)
            & (pg.coalesce(Guest.phone, (pg.lit(100) / Guest.peanut_points).cast("text")) == "x"),
            pg.lit(1),
        ),
        else_=pg.lit(0),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.select(Guest).columns(div_case))
    assert rows == [(0,)]
    q = _single_query(cov)
    assert q.probe_errors == ()


async def test_short_circuit_and_inside_case_condition_false_positive_hit(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest)
        .values(_guest("cc2@savanna.org", phone=None, peanut_points=0))
        .returning(Guest)
    )

    safe_case = pg.case(
        (
            (Guest.peanut_points != 0) & (pg.coalesce(Guest.phone, pg.lit("fallback")) == "x"),
            pg.lit(1),
        ),
        else_=pg.lit(0),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.select(Guest).columns(safe_case))
    assert rows == [(0,)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.COALESCE_ARG) == {
        "arg[0]": False,
        "arg[1]": False,
    }


async def test_short_circuit_uncorrelated_subquery_inside_untaken_branch(dorm_db: TestDB) -> None:
    await dorm_db.one(pg.insert(Dormitory).values(_dorm("LIS")).returning(Dormitory))
    await dorm_db.one(
        pg.insert(Guest).values(_guest("sub@savanna.org", peanut_points=10)).returning(Guest)
    )

    subq = pg.select(Dormitory).where(Dormitory.code == "LIS")
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest).where((Guest.peanut_points > 99_999) & pg.exists(subq))
        )
    assert rows == []
    q = _single_query(cov)
    assert q.probe_errors == ()
    sub_hits = _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE, fragment_exact="code = $1")
    assert sub_hits["true"] is False
    assert sub_hits["false"] is False


async def test_group_by_case_expression_probes_without_grouping_error(dorm_db: TestDB) -> None:
    d_row = await dorm_db.one(pg.insert(Dormitory).values(_dorm("GBC")).returning(Dormitory))
    await dorm_db.all(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=d_row.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_guests=4,
            )
        )
        .returning(Room.room_id)
    )
    await dorm_db.all(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=d_row.dormitory_id,
                number="102",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=1,
            )
        )
        .returning(Room.room_id)
    )

    # 1. GROUP BY CASE expression echoed in SELECT and ORDER BY (no PG 42803).
    size_bucket = pg.case((Room.max_guests > 2, pg.lit("large")), else_=pg.lit("small"))
    with sql_coverage() as cov_gb_case:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .join(Room)
            .columns(Dormitory.code, size_bucket.alias("bucket"), pg.count())
            .group_by(Dormitory.code, size_bucket)
            .order_by(size_bucket.asc())
        )
    assert rows == [("GBC", "large", 1), ("GBC", "small", 1)]
    q_case = _single_query(cov_gb_case)
    assert q_case.probe_errors == ()
    assert _hits_by_outcome(q_case, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}

    # 2. Post-group COALESCE & HAVING wrapping a parameterized GROUP BY CASE expression.
    quad_bucket = pg.case((Room.max_guests == 4, pg.lit("quad")))
    with sql_coverage() as cov_wrapped:
        wrapped_rows = await dorm_db.all(
            pg.select(Room)
            .columns(pg.coalesce(quad_bucket, "other").alias("label"), pg.count())
            .group_by(quad_bucket)
            .having(pg.coalesce(quad_bucket, "other") == "quad")
        )
    assert wrapped_rows == [("quad", 1)]
    q_wrap = _single_query(cov_wrapped)
    assert q_wrap.probe_errors == ()
    assert _hits_by_outcome(q_wrap, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}
    assert _hits_by_outcome(q_wrap, SqlBranchKind.HAVING_PREDICATE) == {
        "true": True,
        "false": True,
    }


async def test_correlated_subquery_and_lateral_inner_branches_live(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("CS1"), _dorm("CS2")]).returning(Dormitory)
    )
    await dorm_db.all(
        pg.insert_many(
            Room,
            [
                Room(
                    dormitory_id=d1.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=4,
                ),
                Room(
                    dormitory_id=d1.dormitory_id,
                    number="201",
                    floor=2,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=1,
                ),
            ],
        )
    )

    # 1. Correlated EXISTS with outer guard & inner predicate -> outer and inner covered.
    d = Dormitory.alias("d")
    corr_exists = pg.exists(
        pg.select(Room).where((Room.dormitory_id == d.dormitory_id) & (Room.floor > 1))
    )
    with sql_coverage() as cov_ex:
        rows = await dorm_db.all(
            pg.select(d)
            .columns(d.code)
            .where((d.code != "NONE") & corr_exists)
            .order_by(d.code.asc())
        )
    assert rows == [("CS1",)]
    q_ex = _single_query(cov_ex)
    assert q_ex.probe_errors == ()
    assert _hits_by_outcome(
        q_ex, SqlBranchKind.WHERE_PREDICATE, fragment_exact="room.floor > $1"
    ) == {
        "true": True,
        "false": True,
    }

    # 2. Correlated IN subquery & scalar subquery with CASE inside SELECT.
    corr_in = pg.in_subquery(
        d.dormitory_id,
        pg.select(Room)
        .columns(Room.dormitory_id)
        .where((Room.dormitory_id == d.dormitory_id) & (Room.max_guests >= 4)),
    )
    corr_scalar = pg.subquery(
        pg.select(Room)
        .columns(pg.case((Room.floor > 1, pg.lit("upper")), else_=pg.lit("lower")))
        .where(Room.dormitory_id == d.dormitory_id)
        .order_by(Room.floor.desc())
        .limit(1)
    )
    with sql_coverage() as cov_in:
        in_rows = await dorm_db.all(
            pg.select(d).columns(d.code, corr_scalar).where(corr_in).order_by(d.code.asc())
        )
    assert in_rows == [("CS1", "upper")]
    q_in = _single_query(cov_in)
    assert q_in.probe_errors == ()
    assert _hits_by_outcome(
        q_in, SqlBranchKind.WHERE_PREDICATE, fragment_exact="room.max_guests >= $1"
    ) == {
        "true": True,
        "false": True,
    }
    assert _hits_by_outcome(q_in, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}

    # 3. Correlated JOIN LATERAL probes inner WHERE + CASE on every outer row (even unmatched).
    r = Room.alias("r")
    lat_tier = pg.case((r.floor > 1, pg.lit("hi")), else_=pg.lit("lo")).alias("tier")
    lat = pg.lateral(
        pg.select(r)
        .columns(
            r.room_id,
            lat_tier,
        )
        .where((r.dormitory_id == d.dormitory_id) & (r.max_guests > 0)),
        alias="lr",
    )
    with sql_coverage() as cov_lat:
        lat_rows = await dorm_db.all(
            pg.select(d)
            .join_lateral(lat, kind=pg.enums.LateralJoinKind.LEFT)
            .columns(d.code, lat[lat_tier])
            .order_by(d.code.asc(), lat[r.room_id].asc())
        )
    assert lat_rows == [("CS1", "lo"), ("CS1", "hi"), ("CS2", None)]
    q_lat = _single_query(cov_lat)
    assert q_lat.probe_errors == ()
    assert _hits_by_outcome(q_lat, SqlBranchKind.JOIN_MATCH) == {"matched": True, "unmatched": True}
    assert _hits_by_outcome(q_lat, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}
    assert _hits_by_outcome(
        q_lat, SqlBranchKind.WHERE_PREDICATE, fragment_exact="r.dormitory_id = d.dormitory_id"
    ) == {"true": True, "false": True}
