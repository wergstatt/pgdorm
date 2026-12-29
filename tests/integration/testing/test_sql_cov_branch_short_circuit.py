"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pgdorm as pgd
from pgdorm.testing import SqlBranchKind, TestDB
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _run_cov,
)
from tests.test_support.dorm import Dormitory, Guest, Room, RoomCategory

_WP = SqlBranchKind.WHERE_PREDICATE
_WC = SqlBranchKind.WHERE_CLAUSE
_CA = SqlBranchKind.CASE_ARM
_CO = SqlBranchKind.COALESCE_ARG
_JM = SqlBranchKind.JOIN_MATCH


async def test_short_circuit_where_and_or_div_by_zero(dorm_db: TestDB) -> None:
    await dorm_db.one(pgd.insert(Guest).values(_guest("zero@savanna.org")).returning(Guest))
    div_pred = (pgd.lit(100) / Guest.peanut_points) > 5
    for pred, kept, count in (
        ((Guest.peanut_points != 0) & div_pred, False, 0),
        ((Guest.peanut_points == 0) | div_pred, True, 1),
    ):
        q = await _run_cov(
            dorm_db,
            pgd.select(Guest).where(pred),
            count=count,
            hits=((_WC, {"kept": kept, "filtered_out": not kept}),),
        )
        assert _hits_by_outcome(q, _WP, fragment_contains="/") == {"true": False, "false": False}


async def test_short_circuit_case_coalesce_nullif_div_by_zero(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("zero2@savanna.org", phone="555-0001")).returning(Guest)
    )
    nested_case = pgd.case(
        (Guest.peanut_points == 0, pgd.lit(0)),
        else_=pgd.case(((pgd.lit(100) / Guest.peanut_points) > 5, pgd.lit(1)), else_=pgd.lit(2)),
    )
    q_case = await _run_cov(dorm_db, pgd.select(Guest).columns(nested_case), rows=[(0,)])
    assert [b.outcome for b in q_case.covered_branches if b.kind == _CA] == ["when[0]"]
    assert [b.outcome for b in q_case.missed_branches if b.kind == _CA] == [
        "else",
        "when[0]",
        "else",
    ]

    q_coal = await _run_cov(
        dorm_db,
        pgd.select(Guest).columns(
            pgd.fn.coalesce(Guest.guest_id, pgd.lit(100) / Guest.peanut_points),
            pgd.fn.coalesce(Guest.phone, (pgd.lit(100) / Guest.peanut_points).cast(str)),
        ),
        count=1,
    )
    assert _hits_by_outcome(q_coal, _CO, fragment_contains="guest_id") == {"arg[0]": True}
    assert _hits_by_outcome(q_coal, _CO, fragment_contains="phone") == {"arg[0]": True}
    assert all(b.outcome != "arg[1]" for b in q_coal.covered_branches if b.kind == _CO)

    q_nullif = await _run_cov(
        dorm_db,
        pgd.select(Guest).columns(
            pgd.fn.nullif(Guest.peanut_points, 0), pgd.fn.nullif(Guest.phone, "other")
        ),
        rows=[(None, "555-0001")],
    )
    assert _hits_by_outcome(
        q_nullif, SqlBranchKind.NULLIF_OUTCOME, fragment_contains="peanut_points"
    ) == {"equal": True, "not_equal": False}
    assert _hits_by_outcome(q_nullif, SqlBranchKind.NULLIF_OUTCOME, fragment_contains="phone") == {
        "equal": False,
        "not_equal": True,
    }


async def test_short_circuit_and_inside_case_conditions(dorm_db: TestDB) -> None:
    await dorm_db.one(pgd.insert(Guest).values(_guest("cc1@savanna.org")).returning(Guest))
    div_case = pgd.case(
        (
            (Guest.peanut_points != 0)
            & (pgd.fn.coalesce(Guest.phone, (pgd.lit(100) / Guest.peanut_points).cast(str)) == "x"),
            pgd.lit(1),
        ),
        else_=pgd.lit(0),
    )
    safe_case = pgd.case(
        (
            (Guest.peanut_points != 0) & (pgd.fn.coalesce(Guest.phone, pgd.lit("fallback")) == "x"),
            pgd.lit(1),
        ),
        else_=pgd.lit(0),
    )
    await _run_cov(dorm_db, pgd.select(Guest).columns(div_case), rows=[(0,)])
    await _run_cov(
        dorm_db,
        pgd.select(Guest).columns(safe_case),
        rows=[(0,)],
        hits=((_CO, {"arg[0]": False, "arg[1]": False}),),
    )


async def test_short_circuit_uncorrelated_subquery_inside_untaken_branch(dorm_db: TestDB) -> None:
    await dorm_db.one(pgd.insert(Dormitory).values(_dorm("LIS")).returning(Dormitory))
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("sub@savanna.org", peanut_points=10)).returning(Guest)
    )
    subq = pgd.select(Dormitory).where(Dormitory.code == "LIS")
    q = await _run_cov(
        dorm_db, pgd.select(Guest).where((Guest.peanut_points > 99_999) & pgd.exists(subq)), rows=[]
    )
    assert _hits_by_outcome(q, _WP, fragment_exact="code = $1") == {"true": False, "false": False}


async def test_group_by_case_expression_probes_without_grouping_error(dorm_db: TestDB) -> None:
    d_row = await dorm_db.one(pgd.insert(Dormitory).values(_dorm("GBC")).returning(Dormitory))
    await dorm_db.all(
        pgd.insert_many(
            Room,
            [
                _room(d_row.dormitory_id, "101", max_guests=4),
                _room(d_row.dormitory_id, "102", category=RoomCategory.PRIVATE, max_guests=1),
            ],
        ).returning(Room.room_id)
    )
    size_bucket = pgd.case((Room.max_guests > 2, pgd.lit("large")), else_=pgd.lit("small"))
    await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join(Room)
        .columns(Dormitory.code, size_bucket.alias("bucket"), pgd.fn.count())
        .group_by(Dormitory.code, size_bucket)
        .order_by(size_bucket.asc()),
        rows=[("GBC", "large", 1), ("GBC", "small", 1)],
        hits=((_CA, {"when[0]": True, "else": True}),),
    )
    quad_bucket = pgd.case((Room.max_guests == 4, pgd.lit("quad")))
    await _run_cov(
        dorm_db,
        pgd.select(Room)
        .columns(pgd.fn.coalesce(quad_bucket, "other").alias("label"), pgd.fn.count())
        .group_by(quad_bucket)
        .having(pgd.fn.coalesce(quad_bucket, "other") == "quad"),
        rows=[("quad", 1)],
        hits=(
            (_CA, {"when[0]": True, "else": True}),
            (SqlBranchKind.HAVING_PREDICATE, {"true": True, "false": True}),
        ),
    )


async def test_correlated_subquery_and_lateral_inner_branches_live(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("CS1"), _dorm("CS2")]).returning(Dormitory)
    )
    await dorm_db.all(
        pgd.insert_many(
            Room,
            [
                _room(d1.dormitory_id, "101", floor=1, max_guests=4),
                _room(d1.dormitory_id, "201", floor=2, category=RoomCategory.PRIVATE, max_guests=1),
            ],
        )
    )
    d = Dormitory.alias("d")
    corr_ex = pgd.exists(
        pgd.select(Room).where((Room.dormitory_id == d.dormitory_id) & (Room.floor > 1))
    )
    q_ex = await _run_cov(
        dorm_db,
        pgd.select(d).columns(d.code).where((d.code != "NONE") & corr_ex).order_by(d.code.asc()),
        rows=[("CS1",)],
    )
    assert _hits_by_outcome(q_ex, _WP, fragment_exact="room.floor > $1") == {
        "true": True,
        "false": True,
    }

    corr_in = pgd.in_subquery(
        d.dormitory_id,
        pgd.select(Room)
        .columns(Room.dormitory_id)
        .where((Room.dormitory_id == d.dormitory_id) & (Room.max_guests >= 4)),
    )
    corr_scalar = pgd.subquery(
        pgd.select(Room)
        .columns(pgd.case((Room.floor > 1, pgd.lit("upper")), else_=pgd.lit("lower")))
        .where(Room.dormitory_id == d.dormitory_id)
        .order_by(Room.floor.desc())
        .limit(1)
    )
    q_in = await _run_cov(
        dorm_db,
        pgd.select(d).columns(d.code, corr_scalar).where(corr_in).order_by(d.code.asc()),
        rows=[("CS1", "upper")],
        hits=((_CA, {"when[0]": True, "else": False}),),
    )
    assert _hits_by_outcome(q_in, _WP, fragment_exact="room.max_guests >= $1") == {
        "true": True,
        "false": True,
    }

    r = Room.alias("r")
    lat_tier = pgd.case((r.floor > 1, pgd.lit("hi")), else_=pgd.lit("lo")).alias("tier")
    lat = pgd.lateral(
        pgd.select(r)
        .columns(r.room_id, lat_tier)
        .where((r.dormitory_id == d.dormitory_id) & (r.max_guests > 0)),
        alias="lr",
    )
    q_lat = await _run_cov(
        dorm_db,
        pgd.select(d)
        .join_lateral(lat, kind=pgd.enums.LateralJoinKind.LEFT)
        .columns(d.code, lat[lat_tier])
        .order_by(d.code.asc(), lat[r.room_id].asc()),
        rows=[("CS1", "lo"), ("CS1", "hi"), ("CS2", None)],
        hits=((_JM, {"matched": True, "unmatched": True}), (_CA, {"when[0]": True, "else": True})),
    )
    assert _hits_by_outcome(q_lat, _WP, fragment_exact="r.dormitory_id = d.dormitory_id") == {
        "true": True,
        "false": True,
    }
