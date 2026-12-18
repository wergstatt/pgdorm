"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage.

Verifies that a SQL branch is marked covered iff PostgreSQL actually evaluated that branch across
3-valued logic, short-circuit guards, 6-stage SELECT pipelines, CTEs/SetOps/LATERAL, and DML
pre-/post-images.
"""

from datetime import date

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from pgdorm.query import SetOp
from pgdorm.testing import (
    SqlBranchKind,
    SqlCoverageRecorder,
    SqlQueryCoverage,
    TestDB,
    sql_coverage,
)
from tests.test_support.dorm import (
    Booking,
    BookingChannel,
    BookingStatus,
    Dormitory,
    Guest,
    LoyaltyTier,
    Region,
    Room,
    RoomCategory,
    Species,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import TempTreeNode
from tests.test_support.factories import create_dorm_schema


def _single_query(cov: SqlCoverageRecorder) -> SqlQueryCoverage:
    report = cov.report()
    non_rollup = [q for q in report.queries if not q.sql.startswith("-- ")]
    assert len(non_rollup) == 1, f"expected 1 query, got {len(non_rollup)}: {non_rollup}"
    return non_rollup[0]


def _hits_by_outcome(
    q: SqlQueryCoverage,
    kind: SqlBranchKind,
    *,
    fragment_contains: str | None = None,
    fragment_exact: str | None = None,
) -> dict[str, bool]:
    covered_ids = {b.branch_id for b in q.covered_branches}
    out: dict[str, bool] = {}
    for b in q.branches:
        if b.kind != kind:
            continue
        if fragment_exact is not None and b.sql_fragment != fragment_exact:
            continue
        if fragment_contains is not None and fragment_contains not in b.sql_fragment:
            continue
        assert b.outcome not in out, (
            f"ambiguous outcome {b.outcome!r} for {kind.value} "
            f"(fragment_contains={fragment_contains!r}, fragment_exact={fragment_exact!r}): {b}"
        )
        out[b.outcome] = b.branch_id in covered_ids
    return out


def _guest(
    email: str,
    *,
    first_name: str = "Jumbo",
    last_name: str = "Savanna",
    phone: str | None = None,
    country: str | None = "KE",
    peanut_points: int = 0,
    species: Species = Species.SAVANNA,
    tier: LoyaltyTier = LoyaltyTier.CALF,
) -> Guest:
    return Guest(
        email=email,
        first_name=first_name,
        last_name=last_name,
        species_type_id=species,
        phone=phone,
        country=country,
        loyalty_tier_type_id=tier,
        peanut_points=peanut_points,
    )


def _dorm(code: str, *, region_id: int | None = None) -> Dormitory:
    return Dormitory(
        code=code,
        name=f"Dorm {code}",
        city="Lisbon",
        country="PT",
        timezone="Europe/Lisbon",
        opened_on=date(2024, 1, 1),
        region_id=region_id,
    )


def _room(dormitory_id: int, number: str, *, floor: int = 1) -> Room:
    return Room(
        dormitory_id=dormitory_id,
        number=number,
        floor=floor,
        room_category_type_id=RoomCategory.BUNK,
        max_guests=2,
    )


# ---------------------------------------------------------------------------
# Attack Vector 1: 3-valued logic (TRUE / FALSE / UNKNOWN)
# ---------------------------------------------------------------------------


async def test_3vl_nullable_vs_not_null_columns(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("a@savanna.org", phone=None, peanut_points=10),
                _guest("b@savanna.org", phone=None, peanut_points=80),
            ],
        ).returning(Guest.guest_id)
    )

    # NOT NULL column must emit strictly 2-valued outcomes (no `unknown`).
    with sql_coverage() as cov_nn:
        rows = await dorm_db.all(pg.select(Guest).where(Guest.peanut_points > 50))
    assert len(rows) == 1
    q_nn = _single_query(cov_nn)
    assert q_nn.probe_errors == ()
    assert _hits_by_outcome(q_nn, SqlBranchKind.WHERE_PREDICATE) == {"true": True, "false": True}

    # Nullable column with NULL-only rows must hit ONLY `unknown`, never `true` or `false`.
    with sql_coverage() as cov_null_only:
        rows = await dorm_db.all(pg.select(Guest).where(Guest.phone == "555-0100"))
    assert rows == []
    q_null = _single_query(cov_null_only)
    assert q_null.probe_errors == ()
    assert _hits_by_outcome(q_null, SqlBranchKind.WHERE_PREDICATE) == {
        "true": False,
        "false": False,
        "unknown": True,
    }

    # Add non-null matching & non-matching phones -> all 3 outcomes become covered.
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("c@savanna.org", phone="555-0100", peanut_points=20),
                _guest("d@savanna.org", phone="555-9999", peanut_points=30),
            ],
        ).returning(Guest.guest_id)
    )
    with sql_coverage() as cov_all3:
        rows = await dorm_db.all(pg.select(Guest).where(Guest.phone == "555-0100"))
    assert len(rows) == 1
    q_all3 = _single_query(cov_all3)
    assert _hits_by_outcome(q_all3, SqlBranchKind.WHERE_PREDICATE) == {
        "true": True,
        "false": True,
        "unknown": True,
    }

    # IS DISTINCT FROM on a nullable column is always 2-valued (no `unknown`).
    with sql_coverage() as cov_2vl:
        await dorm_db.all(pg.select(Guest).where(Guest.phone.is_distinct_from("555-0100")))
    q_2vl = _single_query(cov_2vl)
    assert _hits_by_outcome(q_2vl, SqlBranchKind.WHERE_PREDICATE) == {"true": True, "false": True}


async def test_3vl_outer_joins_nullify_not_null_columns(dorm_db: TestDB) -> None:
    reg_a, _reg_empty = await dorm_db.all(
        pg.insert_many(
            Region,
            [Region(code="AFR", name="Africa"), Region(code="ANT", name="Antarctica")],
        ).returning(Region)
    )
    dorm_with_room, _dorm_empty = await dorm_db.all(
        pg.insert_many(
            Dormitory,
            [_dorm("D1", region_id=reg_a.region_id), _dorm("D2", region_id=None)],
        ).returning(Dormitory)
    )
    await dorm_db.one(
        pg.insert(Room).values(_room(dorm_with_room.dormitory_id, "101", floor=2)).returning(Room)
    )

    # LEFT JOIN nullifies right-table NOT NULL column `Room.floor`.
    with sql_coverage() as cov_left:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.code, Room.floor)
            .where(Room.floor > 1)
        )
    assert len(rows) == 1
    q_left = _single_query(cov_left)
    assert q_left.probe_errors == ()
    assert _hits_by_outcome(q_left, SqlBranchKind.WHERE_PREDICATE) == {
        "true": True,
        "false": False,
        "unknown": True,
    }
    assert _hits_by_outcome(q_left, SqlBranchKind.JOIN_MATCH) == {
        "matched": True,
        "unmatched": True,
    }

    # RIGHT JOIN nullifies left-table NOT NULL column `Room.floor`.
    with sql_coverage() as cov_right:
        rows = await dorm_db.all(
            pg.select(Room)
            .join(Dormitory, kind=pg.enums.JoinKind.RIGHT)
            .columns(Dormitory.code, Room.floor)
            .where(Room.floor > 1)
        )
    assert len(rows) == 1
    q_right = _single_query(cov_right)
    assert q_right.probe_errors == ()
    assert _hits_by_outcome(q_right, SqlBranchKind.WHERE_PREDICATE) == {
        "true": True,
        "false": False,
        "unknown": True,
    }
    assert _hits_by_outcome(q_right, SqlBranchKind.JOIN_MATCH) == {
        "matched": True,
        "unmatched": True,
    }

    # FULL JOIN nullifies BOTH sides' NOT NULL columns (`Dormitory.code` and `Region.code`).
    with sql_coverage() as cov_full:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .join(Region, kind=pg.enums.JoinKind.FULL)
            .columns(Dormitory.code, Region.code)
            .where((Dormitory.code == "D1") & (Region.code == "AFR"))
        )
    assert len(rows) == 1
    q_full = _single_query(cov_full)
    assert q_full.probe_errors == ()
    assert _hits_by_outcome(q_full, SqlBranchKind.JOIN_MATCH) == {
        "matched": True,
        "left_only": True,
        "right_only": True,
    }
    assert _hits_by_outcome(
        q_full, SqlBranchKind.WHERE_PREDICATE, fragment_contains="dormitory.code"
    ) == {"true": True, "false": True, "unknown": True}
    assert "unknown" in _hits_by_outcome(
        q_full, SqlBranchKind.WHERE_PREDICATE, fragment_contains="region.code"
    )


async def test_3vl_self_left_join_must_not_pollute_left_table_nullability(dorm_db: TestDB) -> None:
    root = await dorm_db.one(
        pg.insert(Region).values(Region(code="WORLD", name="World")).returning(Region)
    )
    await dorm_db.one(
        pg.insert(Region)
        .values(Region(code="AFR", name="Africa", parent_region_id=root.region_id))
        .returning(Region)
    )

    parent = Region.alias("parent")
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Region)
            .left_join(parent, on=Region.parent_region_id == parent.region_id)
            .columns(Region.code, parent.code)
            .where(Region.code == "AFR")
        )
    assert len(rows) == 1
    q = _single_query(cov)
    assert q.probe_errors == ()
    pred_hits = _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE)
    assert "unknown" not in pred_hits
    assert pred_hits == {"true": True, "false": True}


async def test_3vl_rollup_cube_grouping_sets_nullify_not_null_columns(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("s1@savanna.org", species=Species.SAVANNA, tier=LoyaltyTier.CALF),
                _guest("s2@savanna.org", species=Species.FOREST, tier=LoyaltyTier.GOLD),
            ],
        ).returning(Guest.guest_id)
    )

    # ROLLUP nullifies NOT NULL `species_type_id` on the grand-total row.
    with sql_coverage() as cov_rollup:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.species_type_id, pg.count())
            .group_by(pg.rollup(Guest.species_type_id))
            .having(Guest.species_type_id == Species.SAVANNA)
        )
    assert len(rows) == 1
    q_rollup = _single_query(cov_rollup)
    assert q_rollup.probe_errors == ()
    assert _hits_by_outcome(q_rollup, SqlBranchKind.HAVING_PREDICATE) == {
        "true": True,
        "false": True,
        "unknown": True,
    }

    # CUBE nullifies NOT NULL `loyalty_tier_type_id` on subtotal/grand-total rows.
    with sql_coverage() as cov_cube:
        await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pg.count())
            .group_by(pg.cube(Guest.species_type_id, Guest.loyalty_tier_type_id))
            .having(Guest.loyalty_tier_type_id == LoyaltyTier.CALF)
        )
    q_cube = _single_query(cov_cube)
    assert q_cube.probe_errors == ()
    assert _hits_by_outcome(q_cube, SqlBranchKind.HAVING_PREDICATE) == {
        "true": True,
        "false": True,
        "unknown": True,
    }

    # GROUPING SETS with empty set `()` nullifies NOT NULL `species_type_id`.
    with sql_coverage() as cov_gs:
        await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.species_type_id, pg.count())
            .group_by(pg.grouping_sets((Guest.species_type_id,), ()))
            .having(Guest.species_type_id == Species.SAVANNA)
        )
    q_gs = _single_query(cov_gs)
    assert q_gs.probe_errors == ()
    assert _hits_by_outcome(q_gs, SqlBranchKind.HAVING_PREDICATE) == {
        "true": True,
        "false": True,
        "unknown": True,
    }


async def test_3vl_grouping_sets_always_present_not_null_col_no_impossible_unknown(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("g1@savanna.org", species=Species.SAVANNA, tier=LoyaltyTier.CALF),
                _guest("g2@savanna.org", species=Species.FOREST, tier=LoyaltyTier.GOLD),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pg.count())
            .group_by(
                pg.grouping_sets(
                    (Guest.species_type_id,),
                    (Guest.species_type_id, Guest.loyalty_tier_type_id),
                )
            )
            .having(Guest.species_type_id == Species.SAVANNA)
        )
    q = _single_query(cov)
    assert q.probe_errors == ()
    having_hits = _hits_by_outcome(q, SqlBranchKind.HAVING_PREDICATE)
    assert "unknown" not in having_hits


async def test_3vl_concat_ws_nullable_separator_emits_unknown(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("cw@savanna.org", phone=None)).returning(Guest)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest).where(
                pg.func("concat_ws", Guest.phone, Guest.first_name, Guest.last_name, returns=str)
                == "x"
            )
        )
    assert rows == []
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE) == {
        "true": False,
        "false": False,
        "unknown": True,
    }


async def test_3vl_subquery_inside_compound_where_loses_not_null_metadata(dorm_db: TestDB) -> None:
    await dorm_db.one(pg.insert(Dormitory).values(_dorm("LIS")).returning(Dormitory))
    await dorm_db.one(
        pg.insert(Guest).values(_guest("sqnn@savanna.org", peanut_points=10)).returning(Guest)
    )

    subq = pg.select(Dormitory).where(Dormitory.code == "LIS")
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest).where((Guest.peanut_points > 0) & pg.exists(subq))
        )
    assert len(rows) == 1
    q = _single_query(cov)
    assert q.probe_errors == ()
    # `Dormitory.code` is NOT NULL in schema -> subquery predicate must NOT emit `unknown`.
    sub_hits = _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE, fragment_exact="code = $1")
    assert "unknown" not in sub_hits


# ---------------------------------------------------------------------------
# Attack Vector 2: Short-circuit & division-by-zero traps
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Attack Vector 3: 6-Stage SELECT evaluation
# ---------------------------------------------------------------------------


async def test_select_6stage_limit_offset_distinct_on_bounds_stage6(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("hi@savanna.org", country="PT", peanut_points=100),
                _guest("lo@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    tier_case = pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("reg"))

    with sql_coverage() as cov_lim:
        rows = await dorm_db.all(
            pg.select(Guest)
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
            pg.select(Guest)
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
            pg.select(Guest)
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
        pg.insert_many(
            Guest,
            [
                _guest("f1@savanna.org", country="PT", peanut_points=10),
                _guest("f2@savanna.org", country="PT", peanut_points=100),
            ],
        ).returning(Guest.guest_id)
    )

    agg_expr = pg.count(pg.case((Guest.peanut_points >= 100, pg.lit(1)), else_=pg.lit(0))).filter(
        Guest.peanut_points >= 50
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.country, agg_expr)
            .group_by(Guest.country)
            .having(pg.count() > 100)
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
        pg.insert_many(
            Guest,
            [
                _guest("pt@savanna.org", country="PT", peanut_points=100),
                _guest("ke@savanna.org", country="KE", peanut_points=0),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(
                Guest.country,
                pg.case((pg.sum(Guest.peanut_points) > 50, pg.lit("hi")), else_=pg.lit("lo")),
            )
            .group_by(Guest.country)
            .having(pg.sum(Guest.peanut_points) > 50)
        )
    assert rows == [("PT", "hi")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_select_post_agg_case_having_div_by_zero_guard(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("ptd@savanna.org", country="PT", peanut_points=100),
                _guest("ked@savanna.org", country="KE", peanut_points=0),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(
                Guest.country,
                pg.case(
                    ((pg.lit(100) / pg.sum(Guest.peanut_points)) > 0, pg.lit("pos")),
                    else_=pg.lit("other"),
                ),
            )
            .group_by(Guest.country)
            .having(pg.sum(Guest.peanut_points) > 0)
        )
    assert rows == [("PT", "pos")]
    q = _single_query(cov)
    assert q.probe_errors == ()


async def test_select_coalesce_wrapping_agg_with_row_level_case(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("ca1@savanna.org", country="PT", peanut_points=100),
                _guest("ca2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    expr = pg.coalesce(
        pg.sum(pg.case((Guest.peanut_points > 50, pg.lit(1)), else_=pg.lit(0))),
        pg.lit(0),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest).columns(Guest.country, expr).group_by(Guest.country)
        )
    assert rows == [("PT", 1)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


async def test_select_having_with_agg_filter_must_not_probe_error(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("hf1@savanna.org", country="PT", peanut_points=100),
                _guest("hf2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.country, pg.count())
            .group_by(Guest.country)
            .having(pg.count().filter(Guest.peanut_points > 50) > 0)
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
        pg.insert_many(
            Guest,
            [
                _guest("w1@savanna.org", peanut_points=10),
                _guest("w2@savanna.org", peanut_points=20),
            ],
        ).returning(Guest.guest_id)
    )

    win_case = pg.case(
        (pg.row_number().over(order_by=[Guest.guest_id.asc()]) == 1, pg.lit("first")),
        else_=pg.lit("other"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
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
        pg.insert_many(
            Guest,
            [
                _guest("d1@savanna.org", country="KE", peanut_points=100),
                _guest("d2@savanna.org", country="PT", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .distinct()
            .columns(
                Guest.country,
                pg.case((Guest.peanut_points > 50, pg.lit("vip")), else_=pg.lit("reg")),
            )
            .order_by(Guest.country.asc())
        )
    assert rows == [("KE", "vip"), ("PT", "reg")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


async def test_select_window_cte_and_case_branch_probe(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("q1@savanna.org", peanut_points=100),
                _guest("q2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    tier_expr = pg.case((Guest.peanut_points > 50, pg.lit("vip")), else_=pg.lit("reg")).alias(
        "tier"
    )
    rn_expr = pg.row_number().over(order_by=[Guest.peanut_points.desc()]).alias("rn")
    ranked = pg.cte(
        "ranked",
        pg.select(Guest).columns(
            Guest.guest_id,
            Guest.peanut_points,
            tier_expr,
            rn_expr,
        ),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.with_(
                ranked,
                query=pg.select(ranked)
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
        pg.insert_many(
            Guest,
            [
                _guest("ob1@savanna.org", peanut_points=100),
                _guest("ob2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    sort_case = pg.case((Guest.peanut_points >= 50, pg.lit(1)), else_=pg.lit(2))
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(Guest.email)
            .order_by(sort_case.asc(), Guest.guest_id.asc())
            .limit(1)
        )
    assert rows == [("ob1@savanna.org",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


# ---------------------------------------------------------------------------
# Attack Vector 4: Subqueries, LATERAL, SetOp, WITH RECURSIVE
# ---------------------------------------------------------------------------


async def test_subqueries_lateral_and_set_ops_soundness(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("D1"), _dorm("D2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pg.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    await dorm_db.all(
        pg.insert_many(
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
    lat = pg.lateral(
        pg.select(r_alias)
        .columns(r_alias.number)
        .where(r_alias.dormitory_id == d_alias.dormitory_id)
        .order_by(r_alias.room_id.asc())
        .limit(1),
        alias="top_room",
    )
    with sql_coverage() as cov_lat:
        rows = await dorm_db.all(
            pg.select(d_alias)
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
    left_q = pg.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 10)
    right_q = pg.select(Guest).columns(Guest.email).where(Guest.country == "PT")
    with sql_coverage() as cov_inter:
        rows = await dorm_db.all(pg.intersect(left_q, right_q))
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
        rows = await dorm_db.all(pg.except_(left_q, right_q))
    assert rows == [("u2@savanna.org",)]
    q_exc = _single_query(cov_exc)
    assert q_exc.probe_errors == ()
    assert _hits_by_outcome(q_exc, SqlBranchKind.SET_OP_BRANCH) == {
        "kept": True,
        "excluded": True,
    }


async def test_set_op_except_all_bag_semantics_soundness(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("b1@savanna.org", country="PT", peanut_points=10),
                _guest("b2@savanna.org", country="PT", peanut_points=80),
            ],
        ).returning(Guest.guest_id)
    )
    left_q = pg.select(Guest).columns(Guest.country).where(Guest.country == "PT")
    right_q = pg.select(Guest).columns(Guest.country).where(Guest.peanut_points >= 50)
    stmt = SetOp(_op=pg.enums.SetOpKind.EXCEPT_ALL, _left=left_q, _right=right_q)

    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert rows == [("PT",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.SET_OP_BRANCH) == {
        "kept": True,
        "excluded": True,
    }


async def test_with_recursive_search_and_cycle_soundness(dorm_db: TestDB) -> None:
    r_root = await dorm_db.one(
        pg.insert(Region).values(Region(code="R0", name="Root")).returning(Region)
    )

    def _build_tree_query() -> pgt.WithQuery[tuple[object, ...]]:
        tree = pg.recursive_cte(
            "tree",
            base=pg.select(Region)
            .columns(Region.region_id, Region.code)
            .where(Region.code == "R0"),
            step=lambda ref: (
                pg.select(Region)
                .join_cte(ref, Region.parent_region_id, ref[Region.region_id])
                .columns(Region.region_id, Region.code)
            ),
            columns=("region_id", "code"),
            search=(pg.enums.SearchOrder.BREADTH, ("region_id",), "seq"),
            cycle=(("region_id",), "is_cycle", "path"),
        )
        return pg.with_(
            tree,
            query=pg.select(tree).columns(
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
        pg.insert(Region)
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
        pg.update(Region)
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
        pg.insert(Region).values(Region(code="SC0", name="Root")).returning(Region)
    )
    await dorm_db.one(
        pg.insert(Region)
        .values(Region(code="SC1", name="Child", parent_region_id=r0.region_id))
        .returning(Region)
    )

    tree = pg.recursive_cte(
        "sc_tree",
        base=pg.select(Region).columns(Region.region_id, Region.code).where(Region.code == "SC0"),
        step=lambda ref: (
            pg.select(Region)
            .join_cte(ref, Region.parent_region_id, ref[Region.region_id])
            .columns(Region.region_id, Region.code)
            .where(Region.code != "NEVER")
        ),
        columns=("region_id", "code"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.with_(tree, query=pg.select(tree).columns(tree[Region.code])))
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()


async def test_with_recursive_cycle_step_probe_must_not_feed_cycle_rows(dorm_db: TestDB) -> None:
    r0 = await dorm_db.one(
        pg.insert(Region).values(Region(code="CY0", name="Root")).returning(Region)
    )
    r1 = await dorm_db.one(
        pg.insert(Region)
        .values(Region(code="CY1", name="Child", parent_region_id=r0.region_id))
        .returning(Region)
    )
    # Close cycle: CY0 -> CY1 -> CY0.
    await dorm_db.execute(
        pg.update(Region).set(parent_region_id=r1.region_id).where(Region.region_id == r0.region_id)
    )

    # Working table progression in PostgreSQL:
    #   base:  (CY0, depth=0)
    #   step1: reads depth=0 -> emits (CY1, depth=1, is_cycle=false)
    #   step2: reads depth=1 -> emits (CY0, depth=2, is_cycle=true) -> STOPPED BY CYCLE!
    # Therefore `step` NEVER sees a row with `depth >= 2` in PostgreSQL!
    depth_zero = pg.lit(0).alias("depth")
    tree = pg.recursive_cte(
        "cyc_tree",
        base=pg.select(Region).columns(Region.region_id, depth_zero).where(Region.code == "CY0"),
        step=lambda ref: (
            pg.select(ref)
            .join(Region, on=Region.parent_region_id == ref[Region.region_id])
            .columns(
                Region.region_id,
                pg.case(
                    (ref[depth_zero] >= 2, pg.lit(99)),
                    else_=ref[depth_zero] + 1,
                ).alias("depth"),
            )
        ),
        columns=("region_id", "depth"),
        cycle=(("region_id",), "is_cycle", "path"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.with_(
                tree,
                query=pg.select(tree).columns(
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
        pg.insert_many(
            Guest,
            [
                _guest("ua1@savanna.org", peanut_points=100),
                _guest("ua2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    left_q = pg.select(Guest).columns(Guest.email).where(Guest.peanut_points >= 50)
    right_q = pg.select(Guest).columns(Guest.email).where(Guest.peanut_points < 50)
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.union_all(left_q, right_q).limit(1))
    assert rows == [("ua1@savanna.org",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.SET_OP_BRANCH) == {
        "left_non_empty": True,
        "right_non_empty": False,
    }


async def test_left_join_on_case_must_not_evaluate_on_null_extended_rows(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("J1"), _dorm("J2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pg.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )

    on_expr = (Dormitory.dormitory_id == Room.dormitory_id) & pg.case(
        (Room.floor > 0, pg.lit(True)),
        else_=pg.lit(False),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Dormitory).left_join(Room, on=on_expr).columns(Dormitory.code, Room.number)
        )
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_chained_left_join_then_right_join_must_not_falsify_left_join_unmatched(
    dorm_db: TestDB,
) -> None:
    reg_used, _reg_unused = await dorm_db.all(
        pg.insert_many(
            Region,
            [Region(code="USED", name="Used"), Region(code="FREE", name="Free")],
        ).returning(Region)
    )
    d1 = await dorm_db.one(
        pg.insert(Dormitory).values(_dorm("C1", region_id=reg_used.region_id)).returning(Dormitory)
    )
    await dorm_db.one(pg.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .left_join(Room)
            .join(Region, kind=pg.enums.JoinKind.RIGHT)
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
        pg.insert_many(Dormitory, [_dorm("O1"), _dorm("O2")]).returning(Dormitory)
    )
    await dorm_db.one(pg.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))

    d = Dormitory.alias("d")
    corr_scalar = pg.subquery(
        pg.select(Room)
        .columns(Room.number)
        .order_by(
            pg.case((Room.dormitory_id == d.dormitory_id, pg.lit(0)), else_=pg.lit(1)).asc(),
            Room.room_id.asc(),
        )
        .limit(1)
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.select(d).columns(d.code, corr_scalar).order_by(d.code.asc()))
    assert rows == [("O1", "101"), ("O2", "101")]
    q = _single_query(cov)
    assert q.probe_errors == ()
    if q.branches:
        assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": True}


# ---------------------------------------------------------------------------
# Attack Vector 5: DML pre-image & conflict branches
# ---------------------------------------------------------------------------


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


async def test_dml_merge_basic_matched_and_unmatched_arms(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("m_hit@savanna.org", peanut_points=10)).returning(Guest)
    )

    def _merge(rows: list[StageGuestFeed]) -> pgt.Executable[object]:
        return (
            pg.merge(Guest)
            .using_rows(rows)
            .on(Guest.email)
            .when_matched_update(
                peanut_points=pg.case(
                    (Guest.peanut_points >= 50, Guest.peanut_points + 10),
                    else_=Guest.peanut_points + 1,
                )
            )
            .when_not_matched_insert(by_name=True)
            .returning(pg.merge_action(), Guest.email)
        )

    # Matched-only batch: clause[0] hit, clause[1] NOT hit, SET CASE hits `else` only.
    with sql_coverage() as cov_m:
        res_m = await dorm_db.all(
            _merge(
                [
                    StageGuestFeed(
                        email="m_hit@savanna.org",
                        first_name="Hit",
                        last_name="Row",
                        species_type_id=Species.SAVANNA,
                    )
                ]
            )
        )
    assert res_m == [("UPDATE", "m_hit@savanna.org")]
    q_m = _single_query(cov_m)
    assert q_m.probe_errors == ()
    assert _hits_by_outcome(q_m, SqlBranchKind.MERGE_ARM) == {
        "clause[0]:matched": True,
        "clause[1]:unmatched": False,
    }
    assert _hits_by_outcome(q_m, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}

    # Unmatched-only batch: clause[0] NOT hit, clause[1] hit, SET CASE NOT hit!
    with sql_coverage() as cov_u:
        res_u = await dorm_db.all(
            _merge(
                [
                    StageGuestFeed(
                        email="m_new@savanna.org",
                        first_name="New",
                        last_name="Row",
                        species_type_id=Species.FOREST,
                    )
                ]
            )
        )
    assert res_u == [("INSERT", "m_new@savanna.org")]
    q_u = _single_query(cov_u)
    assert q_u.probe_errors == ()
    assert _hits_by_outcome(q_u, SqlBranchKind.MERGE_ARM) == {
        "clause[0]:matched": False,
        "clause[1]:unmatched": True,
    }
    assert _hits_by_outcome(q_u, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": False}


async def test_dml_merge_returning_must_not_evaluate_on_do_nothing_rows(
    dorm_db: TestDB,
) -> None:
    stmt = (
        pg.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="ghost@savanna.org",
                    first_name="Ghost",
                    last_name="Elephant",
                    species_type_id=Species.SAVANNA,
                    peanut_points=10,
                )
            ]
        )
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points + 1)
        .when_not_matched_do_nothing()
        .returning(pg.case((Guest.guest_id > 0, pg.lit("has_id")), else_=pg.lit("none")))
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert rows == []
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.MERGE_ARM) == {
        "clause[0]:matched": False,
        "clause[1]:unmatched": True,
    }
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": False}


async def test_dml_merge_returning_case_must_observe_post_update_values(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Guest).values(_guest("mret@savanna.org", phone="555-OLD")).returning(Guest)
    )

    # `Guest.phone` does not exist on `StageGuestFeed`, so it is unambiguous in MERGE RETURNING.
    # MERGE updates `phone` from '555-OLD' -> '555-VIP'; PG RETURNING evaluates '555-VIP'
    # (`when[0]`), whereas the BeforeMain probe evaluates pre-update '555-OLD' (`else`).
    stmt = (
        pg.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="mret@savanna.org",
                    first_name="Upd",
                    last_name="Row",
                    species_type_id=Species.SAVANNA,
                )
            ]
        )
        .on(Guest.email)
        .when_matched_update(phone=pg.lit("555-VIP"))
        .when_not_matched_do_nothing()
        .returning(pg.case((Guest.phone == "555-VIP", pg.lit("updated")), else_=pg.lit("old")))
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert rows == [("updated",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_3vl_range_lower_upper_and_null_returning_builtins(dorm_db: TestDB) -> None:
    dorm = await dorm_db.one(pg.insert(Dormitory).values(_dorm("RNG")).returning(Dormitory))
    guest = await dorm_db.one(
        pg.insert(Guest).values(_guest("rng@savanna.org", first_name="Jumbo")).returning(Guest)
    )
    await dorm_db.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guest.guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    booking_channel_type_id=BookingChannel.DIRECT,
                    stay=pg.Range(empty=True),
                    reference_code="BK-EMPTY-1",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guest.guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    booking_channel_type_id=BookingChannel.DIRECT,
                    stay=pg.Range(lower=date(2025, 6, 1), upper=date(2025, 6, 5)),
                    reference_code="BK-BOUND-1",
                ),
            ],
        ).returning(Booking.booking_id)
    )

    # lower(NOT NULL range col) returns NULL on 'empty' -> must emit and hit `unknown`.
    with sql_coverage() as cov_range:
        rows = await dorm_db.all(
            pg.select(Booking).where(
                pg.func("lower", Booking.stay, returns=date) > date(2025, 1, 1)
            )
        )
    assert len(rows) == 1
    q_range = _single_query(cov_range)
    assert q_range.probe_errors == ()
    assert _hits_by_outcome(q_range, SqlBranchKind.WHERE_PREDICATE) == {
        "true": True,
        "false": False,
        "unknown": True,
    }

    # COALESCE(lower(stay), upper(stay)) hits `all_null` on empty range despite NOT NULL `stay`.
    with sql_coverage() as cov_coal:
        await dorm_db.all(
            pg.select(Booking).columns(
                pg.coalesce(
                    pg.func("lower", Booking.stay, returns=date),
                    pg.func("upper", Booking.stay, returns=date),
                )
            )
        )
    q_coal = _single_query(cov_coal)
    assert q_coal.probe_errors == ()
    assert _hits_by_outcome(q_coal, SqlBranchKind.COALESCE_ARG) == {
        "arg[0]": True,
        "arg[1]": False,
        "all_null": True,
    }

    # substring() regex mismatch on NOT NULL Guest.first_name hits `unknown`.
    with sql_coverage() as cov_sub:
        rows = await dorm_db.all(
            pg.select(Guest).where(
                pg.func("substring", Guest.first_name, "zzz", returns=str) == "x"
            )
        )
    assert rows == []
    q_sub = _single_query(cov_sub)
    assert q_sub.probe_errors == ()
    assert _hits_by_outcome(q_sub, SqlBranchKind.WHERE_PREDICATE) == {
        "true": False,
        "false": False,
        "unknown": True,
    }

    # Deceptive STABLE xact-id inspector in UPDATE RETURNING must be unprobeable (no divergence).
    with sql_coverage() as cov_xid:
        xid_rows = await dorm_db.all(
            pg.update(Guest)
            .set(peanut_points=25)
            .where(Guest.guest_id == guest.guest_id)
            .returning(
                pg.case(
                    (pg.func("pg_current_xact_id_if_assigned").is_not_null(), pg.lit("assigned")),
                    else_=pg.lit("none"),
                )
            )
        )
    assert xid_rows == [("assigned",)]
    q_xid = _single_query(cov_xid)
    assert q_xid.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"
    assert q_xid.probe_errors == ()


async def test_cte_lateral_shadowing_and_correlated_subquery_coverage(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("SH1"), _dorm("SH2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pg.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    guest = await dorm_db.one(pg.insert(Guest).values(_guest("sh@savanna.org")).returning(Guest))
    await dorm_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=d1.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pg.Range(lower=date(2025, 7, 1), upper=date(2025, 7, 3)),
                reference_code="BK-SH-1",
            )
        )
        .returning(Booking)
    )

    # LEFT JOIN CTE named "room" omitting `room_id` wraps with `_cov_j0` instead of `room.room_id`.
    room_cte = pg.cte("room", pg.select(Room).columns(Room.dormitory_id, Room.floor))
    with sql_coverage() as cov_lj:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .join_cte(room_cte, Dormitory.dormitory_id, "dormitory_id", kind=pg.enums.JoinKind.LEFT)
            .columns(Dormitory.code, room_cte[Room.floor])
        )
    assert len(rows) == 2
    q_lj = _single_query(cov_lj)
    assert q_lj.probe_errors == ()
    assert _hits_by_outcome(q_lj, SqlBranchKind.JOIN_MATCH) == {"matched": True, "unmatched": True}

    # INNER JOIN CTE named "room" outputting NULL `floor` shadows NOT NULL Room.floor -> `unknown`.
    null_floor = pg.nullif(Room.floor, 2).alias("floor")
    room_null_cte = pg.cte(
        "room",
        pg.select(Dormitory).left_join(Room).columns(Dormitory.dormitory_id, null_floor),
    )
    with sql_coverage() as cov_ij:
        rows = await dorm_db.all(
            pg.select(Dormitory)
            .join_cte(room_null_cte, Dormitory.dormitory_id, "dormitory_id")
            .columns(Dormitory.code)
            .where(room_null_cte[null_floor] > 1)
        )
    assert rows == []
    q_ij = _single_query(cov_ij)
    assert q_ij.probe_errors == ()
    assert _hits_by_outcome(q_ij, SqlBranchKind.WHERE_PREDICATE) == {
        "true": False,
        "false": False,
        "unknown": True,
    }

    # LEFT JOIN LATERAL aliased "room" with ON predicate shadows NOT NULL Room.floor -> `unknown`.
    lat_room = pg.lateral(
        pg.select(Room).columns(Room.dormitory_id, null_floor).limit(1),
        alias="room",
    )
    with sql_coverage() as cov_lat:
        await dorm_db.all(
            pg.select(Dormitory)
            .join_lateral(
                lat_room,
                kind=pg.enums.LateralJoinKind.LEFT,
                on=lat_room[null_floor] > 1,
            )
            .columns(Dormitory.code)
        )
    q_lat = _single_query(cov_lat)
    assert q_lat.probe_errors == ()
    assert _hits_by_outcome(q_lat, SqlBranchKind.JOIN_PREDICATE) == {
        "true": False,
        "false": False,
        "unknown": True,
    }

    # UPDATE ... FROM CTE named "room" must shadow NOT NULL Room.floor -> `unknown`.
    with sql_coverage() as cov_upd:
        await dorm_db.all(
            pg.update(Dormitory)
            .from_(room_null_cte)
            .set(name="Updated")
            .where(
                (Dormitory.dormitory_id == room_null_cte[Dormitory.dormitory_id])
                & (room_null_cte[null_floor] > 1)
            )
            .returning(Dormitory.code)
        )
    q_upd = _single_query(cov_upd)
    assert q_upd.probe_errors == ()
    assert _hits_by_outcome(
        q_upd, SqlBranchKind.WHERE_PREDICATE, fragment_contains="room.floor"
    ) == {"true": False, "false": False, "unknown": True}

    # Correlated EXISTS referencing outer CTE and outer LATERAL must not crash standalone probes.
    g_cte = pg.cte("guest_ids", pg.select(Guest).columns(Guest.guest_id, Guest.email))
    corr_cte_sub = pg.select(Booking).where(Booking.primary_guest_id == g_cte[Guest.guest_id])
    with sql_coverage() as cov_corr_cte:
        cte_rows = await dorm_db.all(
            pg.select(g_cte).columns(g_cte[Guest.email]).where(pg.exists(corr_cte_sub))
        )
    assert cte_rows == [("sh@savanna.org",)]
    assert _single_query(cov_corr_cte).probe_errors == ()

    lat_g = pg.lateral(pg.select(Guest).columns(Guest.guest_id).limit(1), alias="lat_g")
    corr_lat_sub = pg.select(Booking).where(Booking.primary_guest_id == lat_g[Guest.guest_id])
    with sql_coverage() as cov_corr_lat:
        lat_rows = await dorm_db.all(
            pg.select(Dormitory)
            .join_lateral(lat_g, kind=pg.enums.LateralJoinKind.LEFT)
            .columns(Dormitory.code)
            .where(pg.exists(corr_lat_sub))
        )
    assert len(lat_rows) == 2
    assert _single_query(cov_corr_lat).probe_errors == ()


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


async def test_merge_not_matched_by_source_and_conditional_fallthrough_live(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("keep@savanna.org", peanut_points=10),
                _guest("upd@savanna.org", peanut_points=20),
                _guest("stale-del@savanna.org", peanut_points=0),
                _guest("stale-upd@savanna.org", peanut_points=5),
            ],
        )
    )
    feed = [
        StageGuestFeed(
            email="keep@savanna.org",
            first_name="Keep",
            last_name="Zero",
            species_type_id=Species.SAVANNA,
            peanut_points=0,  # matched, fails `s.peanut_points > 0` -> matched_fallthrough!
        ),
        StageGuestFeed(
            email="upd@savanna.org",
            first_name="Upd",
            last_name="Pos",
            species_type_id=Species.SAVANNA,
            peanut_points=99,  # matched, passes `s.peanut_points > 0` -> clause[0]:matched!
        ),
        StageGuestFeed(
            email="new@savanna.org",
            first_name="New",
            last_name="Guest",
            species_type_id=Species.SAVANNA,
            peanut_points=7,  # unmatched by target -> clause[1]:unmatched!
        ),
    ]
    stmt = (
        pg.merge(Guest)
        .using_rows(feed)
        .on(Guest.email)
        .when_matched_update(
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
            where=StageGuestFeed.peanut_points > 0,
        )
        .when_not_matched_insert(by_name=True)
        .when_not_matched_by_source_delete(where=Guest.peanut_points == 0)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pg.lit(1)),
            where=Guest.peanut_points > 10,
        )
        .returning(pg.merge_action(), Guest.email, Guest.peanut_points)
    )
    with sql_coverage() as cov:
        results = await dorm_db.all(stmt)
    by_email = {email: (act, pts) for act, email, pts in results}
    assert by_email == {
        "upd@savanna.org": ("UPDATE", 99),
        "new@savanna.org": ("INSERT", 7),
        "stale-del@savanna.org": ("DELETE", 0),
    }
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.MERGE_ARM) == {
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
    # 1. UPDATE ... FROM CTE projecting NOT NULL columns emits zero unreachable `unknown` branches
    gp_cte = pg.cte(
        "gp", pg.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_cte = pg.with_(
        gp_cte,
        query=(
            pg.update(TempTreeNode)
            .from_(gp_cte)
            .set(parent_id=gp_cte[TempTreeNode.parent_id])
            .where(
                (TempTreeNode.parent_id == gp_cte[TempTreeNode.node_id])
                & (gp_cte[TempTreeNode.parent_id] != TempTreeNode.parent_id)
            )
            .returning(TempTreeNode.node_id, TempTreeNode.parent_id)
        ),
    )
    async with pg_db.transaction() as tx:
        await tx.stage(
            TempTreeNode,
            [
                TempTreeNode(node_id=1, parent_id=1),
                TempTreeNode(node_id=2, parent_id=1),
                TempTreeNode(node_id=3, parent_id=2),
            ],
        )
        with sql_coverage() as cov_cte:
            rows = await tx.all(stmt_cte)
            rows_converged = await tx.all(stmt_cte)
    assert rows == [(3, 1)]
    assert rows_converged == []
    q_cte = _single_query(cov_cte)
    assert q_cte.probe_errors == ()
    assert not any(b.outcome == "unknown" for b in q_cte.branches)
    assert q_cte.total_count > 0
    assert q_cte.covered_count == q_cte.total_count

    # 2. Self-join UPDATE ... FROM t AS gp and DELETE ... USING t AS gp achieve 100% SQL branch cov
    gp = TempTreeNode.alias("gp")
    stmt_upd = (
        pg.update(TempTreeNode)
        .from_(gp)
        .set(parent_id=gp.parent_id)
        .where((TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id))
        .returning(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_del = (
        pg.delete(TempTreeNode)
        .using(gp)
        .where((TempTreeNode.parent_id == gp.node_id) & (TempTreeNode.node_id != gp.node_id))
        .returning(TempTreeNode.node_id)
    )
    async with pg_db.transaction() as tx:
        await tx.stage(
            TempTreeNode,
            [
                TempTreeNode(node_id=1, parent_id=1),
                TempTreeNode(node_id=2, parent_id=1),
                TempTreeNode(node_id=3, parent_id=2),
            ],
        )
        with sql_coverage() as cov_alias:
            u_rows = await tx.all(stmt_upd)
            u_rows_converged = await tx.all(stmt_upd)
            d_rows = await tx.all(stmt_del)
            d_rows_converged = await tx.all(stmt_del)
    assert u_rows == [(3, 1)]
    assert u_rows_converged == []
    assert sorted(r[0] for r in d_rows) == [2, 3]
    assert d_rows_converged == []
    for q_alias in cov_alias.report().queries:
        assert q_alias.probe_errors == ()
        assert not any(b.outcome == "unknown" for b in q_alias.branches)
        assert q_alias.total_count > 0
        assert q_alias.covered_count == q_alias.total_count
