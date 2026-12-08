"""Adversarial live-PostgreSQL 19 soundness tests for structural SQL AST branch coverage.

Every test probes the core soundness contract:
    "a SQL branch is marked covered iff PostgreSQL actually evaluated that branch."

Confirmed soundness violations are marked
``@pytest.mark.xfail(strict=True, reason="SOUNDNESS BUG: ...")`` so the suite exits 0 while pinning
every confirmed bug and passing invariant proof.
"""

from datetime import date

import pytest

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
    Dormitory,
    Guest,
    LoyaltyTier,
    Region,
    Room,
    RoomCategory,
    Species,
    StageGuestFeed,
)
from tests.test_support.factories import create_dorm_schema


def _single_query(cov: SqlCoverageRecorder) -> SqlQueryCoverage:
    report = cov.report()
    assert len(report.queries) == 1, (
        f"expected 1 query, got {len(report.queries)}: {report.queries}"
    )
    return report.queries[0]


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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: NullabilityEnv::from_select inserts bare j.table into nullable_relations "
        "on self-LEFT JOIN with alias, polluting the preserved left-side NOT NULL columns with "
        "impossible `unknown` branches"
    ),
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: NullabilityEnv::with_grouping_nulls marks every column mentioned in "
        "GROUPING SETS as nullable even when a NOT NULL column appears in every grouping set, "
        "emitting an unreachable `unknown` branch"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: func_can_be_null classifies `concat_ws` as unconditionally non-null, "
        "omitting the `unknown` outcome even though PostgreSQL returns NULL when the separator "
        "argument is NULL"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: Expr binary operators (& / |) drop `_subqueries`, so "
        "extract_not_null_cols loses schema NOT NULL metadata for tables inside subqueries "
        "combined with AND/OR and emits impossible `unknown` branches"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: extract_expr_branches does not guard RHS of AND/OR with short-circuit "
        "guards inside CASE WHEN conditions, causing a PostgreSQL 22012 division-by-zero probe "
        "crash when PostgreSQL short-circuits"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: extract_expr_branches does not guard RHS of AND/OR inside CASE WHEN "
        "conditions, falsely marking a short-circuited COALESCE arm as covered"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: extract_expr_branches pushes uncorrelated subqueries unconditionally "
        "ignoring enclosing short-circuit guards, marking subquery branches covered even when "
        "PostgreSQL short-circuits and never executes the subquery"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: GroupedSelect stage (write_grouped_stage) omits HAVING and LIMIT, "
        "falsely marking post-aggregate SELECT-list CASE arms covered on filtered-out groups"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: GroupedSelect stage omits HAVING, causing a 22012 division-by-zero probe "
        "crash when HAVING guards a post-aggregate division in the SELECT list"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_select_items_probes routes COALESCE(sum(CASE ...), 0) into "
        "GroupedSelect, emitting ungrouped column probes inside GROUP BY and failing with PG 42803"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: HAVING containing aggregate FILTER (WHERE <row_col>) extracts row-level "
        "AggFilterPredicate probes into GroupedSelect (GROUP BY), failing with PG 42803"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: WindowQualify stage omits LIMIT/OFFSET/QUALIFY, so a window-bearing "
        "SELECT-list CASE runs on row 2 excluded by LIMIT 1 and falsely marks `else` covered"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: write_bounded_select_inner emits `SELECT DISTINCT (<probe_bools>) ... "
        "ORDER BY <user_col>` without projecting ORDER BY columns, crashing with PG 42P10"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: write_bounded_stage only projects `_c0..` and hoisted window columns "
        "inside `_cov_q`, failing with PG 42703 when QUALIFY also references a plain table column"
    ),
)
async def test_select_qualify_with_non_window_predicate_and_stage6_case(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                _guest("q1@savanna.org", peanut_points=100),
                _guest("q2@savanna.org", peanut_points=10),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pg.select(Guest)
            .columns(
                Guest.guest_id,
                Guest.peanut_points,
                pg.case((Guest.peanut_points > 50, pg.lit("vip")), else_=pg.lit("reg")),
            )
            .qualify(
                (pg.row_number().over(order_by=[Guest.peanut_points.desc()]) == 1)
                & (Guest.peanut_points >= 0)
            )
        )
    assert [r[2] for r in rows] == ["vip"]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_select_probe puts ORDER BY expressions into BoundedProj (after "
        "LIMIT 1), missing CASE arms PostgreSQL actually evaluated on rows 2..N while sorting"
    ),
)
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
# Attack Vector 4: Subqueries, LATERAL, LateralJsonb, SetOp, WITH RECURSIVE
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
            .columns(d_alias.code, lat.col("number"))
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_set_op_probe emits set-semantics EXCEPT for EXCEPT ALL, "
        "falsely marking `kept=False` when bag-semantics EXCEPT ALL actually returns rows"
    ),
)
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
                .join_cte(ref, Region.parent_region_id, ref.col("region_id"))
                .columns(Region.region_id, Region.code)
            ),
            columns=("region_id", "code"),
            search=(pg.enums.SearchOrder.BREADTH, ("region_id",), "seq"),
            cycle=(("region_id",), "is_cycle", "path"),
        )
        return pg.with_(
            tree,
            query=pg.select(tree).columns(
                tree.col("region_id"), tree.col("code"), tree.col("is_cycle")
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: write_flat_select_stage sets w.default_schema to the table's schema "
        "(`core`), causing write_join_clause on a CTE join inside a recursive step to emit "
        "`JOIN core.<cte_name>` and fail with PG 42P01"
    ),
)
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
            .join_cte(ref, Region.parent_region_id, ref.col("region_id"))
            .columns(Region.region_id, Region.code)
            .where(Region.code != "NEVER")
        ),
        columns=("region_id", "code"),
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(pg.with_(tree, query=pg.select(tree).columns(tree.col("code"))))
    assert len(rows) == 2
    q = _single_query(cov)
    assert q.probe_errors == ()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_with_probe probes the recursive step against the full final CTE "
        "including `is_cycle = true` rows that PostgreSQL's CYCLE clause never feeds back into "
        "the working table, falsely marking unreachable step branches as covered"
    ),
)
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
    tree = pg.recursive_cte(
        "cyc_tree",
        base=pg.select(Region)
        .columns(Region.region_id, pg.lit(0).alias("depth"))
        .where(Region.code == "CY0"),
        step=lambda ref: (
            pg.select(ref)
            .join(Region, on=Region.parent_region_id == ref.col("region_id"))
            .columns(
                Region.region_id,
                pg.case(
                    (ref.col("depth", int) >= 2, pg.lit(99)),
                    else_=ref.col("depth", int) + 1,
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
                    tree.col("region_id"), tree.col("depth"), tree.col("is_cycle")
                ),
            )
        )
    assert all(r[1] != 99 for r in rows)
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": False, "else": True}


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_lateral_jsonb_probe ignores `stmt.limit` / `stmt.order_by`, "
        "falsely marking `JoinMatch:unmatched` covered from parent rows excluded by LIMIT 1"
    ),
)
async def test_lateral_jsonb_limit_must_bound_join_match(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("L1"), _dorm("L2")]).returning(Dormitory)
    )
    await dorm_db.one(pg.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))

    stmt = (
        pg.lateral_jsonb(
            Dormitory,
            Room,
            on=(Dormitory.dormitory_id, Room.dormitory_id),
            fields=(Room.number,),
            alias="rooms",
            parent_cols=(Dormitory.dormitory_id, Dormitory.code),
        )
        .order_by(Dormitory.dormitory_id.asc())
        .limit(1)
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert len(rows) == 1
    assert rows[0][1] == "L1"
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.JOIN_MATCH) == {
        "matched": True,
        "unmatched": False,
    }


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_set_op_probe ignores `SetOpStmt.limit`, probing the unexecuted "
        "right arm of `UNION ALL ... LIMIT 1` and falsely marking `right_non_empty=True`"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_join_and_where_probes evaluates JOIN ON CASE expressions in "
        "FlatSelect after LEFT JOIN null-extension, falsely marking `else` hit on unmatched rows"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: chained `LEFT JOIN B ... RIGHT JOIN C` causes C's unmatched rows "
        "(A=NULL, B=NULL, C=c) to satisfy `B.pk IS NULL`, falsely marking `LEFT JOIN B` unmatched"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: is_subquery_correlated ignores ORDER BY, so a correlated scalar subquery "
        "referencing the outer table only in ORDER BY becomes a standalone probe where "
        "`room.dormitory_id = d.dormitory_id` degenerates into `dormitory_id = dormitory_id`"
    ),
)
async def test_correlated_subquery_referencing_outer_in_order_by_misclassified(
    dorm_db: TestDB,
) -> None:
    d1, _d2 = await dorm_db.all(
        pg.insert_many(Dormitory, [_dorm("O1"), _dorm("O2")]).returning(Dormitory)
    )
    await dorm_db.one(pg.insert(Room).values(_room(d1.dormitory_id, "101")).returning(Room))

    d = Dormitory.alias("d")
    corr_scalar = pg.scalar(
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
    where_ins = _hits_by_outcome(q_ins, SqlBranchKind.WHERE_PREDICATE)
    assert where_ins["true"] is False
    assert where_ins["false"] is False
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
    where_skip = _hits_by_outcome(q_skip, SqlBranchKind.WHERE_PREDICATE)
    assert where_skip["true"] is False
    assert where_skip["false"] is True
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: ON CONFLICT DO UPDATE WHERE rewrites EXCLUDED.<col> to `s.<col>` without "
        "registering alias `s` in NullabilityEnv, emitting an unreachable `unknown` branch for "
        "NOT NULL EXCLUDED columns"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: DupDetect and SrcLeftJoinTarget hardcode NULLS DISTINCT semantics "
        "(`s.col IS NOT NULL` and `t.col = s.col`), falsely reporting `conflicted=False` on a "
        "UNIQUE NULLS NOT DISTINCT index when PostgreSQL skips duplicate NULL keys"
    ),
)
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
        StageGuestFeed.preferences,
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
                Guest.preferences,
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: UPDATE ... RETURNING expressions are probed BeforeMain on pre-update row "
        "values rather than post-update values, marking the opposite CASE arm as covered"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_insert_probe ignores `stmt.returning`, omitting all CASE/COALESCE/"
        "NULLIF branches inside `INSERT ... RETURNING`"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: collect_merge_clause_probes extracts MERGE RETURNING expressions with no "
        "guard (`&[]`), falsely marking CASE arms covered on WHEN NOT MATCHED THEN DO NOTHING rows "
        "that never emit RETURNING tuples"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SOUNDNESS BUG: MERGE ... RETURNING expressions are probed BeforeMain on pre-update target "
        "columns rather than post-update values, marking the opposite CASE arm as covered"
    ),
)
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
