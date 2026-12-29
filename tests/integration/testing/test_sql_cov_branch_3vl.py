"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

from datetime import date

import pgdorm as pgd
from pgdorm.testing import SqlBranchKind, TestDB
from tests.integration.testing._branch_helpers import (
    _booking,
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _run_cov,
)
from tests.test_support.dorm import Booking, Dormitory, Guest, LoyaltyTier, Region, Room, Species

_WP = SqlBranchKind.WHERE_PREDICATE
_HP = SqlBranchKind.HAVING_PREDICATE
_JM = SqlBranchKind.JOIN_MATCH


async def test_3vl_nullable_vs_not_null_columns(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [_guest("a@savanna.org", peanut_points=10), _guest("b@savanna.org", peanut_points=80)],
        )
        .returning(Guest.guest_id)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(Guest.peanut_points > 50),
        count=1,
        hits=((_WP, {"true": True, "false": True}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(Guest.phone == "555-0100"),
        rows=[],
        hits=((_WP, {"true": False, "false": False, "unknown": True}),),
    )

    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("c@savanna.org", phone="555-0100", peanut_points=20),
                _guest("d@savanna.org", phone="555-9999", peanut_points=30),
            ],
        )
        .returning(Guest.guest_id)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(Guest.phone == "555-0100"),
        count=1,
        hits=((_WP, {"true": True, "false": True, "unknown": True}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(Guest.phone.is_distinct_from("555-0100")),
        hits=((_WP, {"true": True, "false": True}),),
    )


async def test_3vl_outer_joins_nullify_not_null_columns(dorm_db: TestDB) -> None:
    reg_a, _ = await dorm_db.all(
        pgd.insert(Region)
        .values([Region(code="AFR", name="Africa"), Region(code="ANT", name="Antarctica")])
        .returning(Region)
    )
    d1, _ = await dorm_db.all(
        pgd.insert(Dormitory)
        .values([_dorm("D1", region_id=reg_a.region_id), _dorm("D2")])
        .returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )

    for stmt in (
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.code, Room.floor)
        .where(Room.floor > 1),
        pgd.select(Room)
        .join(Dormitory, kind=pgd.enums.JoinKind.RIGHT)
        .columns(Dormitory.code, Room.floor)
        .where(Room.floor > 1),
    ):
        await _run_cov(
            dorm_db,
            stmt,
            count=1,
            hits=(
                (_WP, {"true": True, "false": False, "unknown": True}),
                (_JM, {"matched": True, "unmatched": True}),
            ),
        )

    q_full = await _run_cov(
        dorm_db,
        pgd.select(Dormitory)
        .join(Region, kind=pgd.enums.JoinKind.FULL)
        .columns(Dormitory.code, Region.code)
        .where((Dormitory.code == "D1") & (Region.code == "AFR")),
        count=1,
        hits=((_JM, {"matched": True, "left_only": True, "right_only": True}),),
    )
    assert _hits_by_outcome(q_full, _WP, fragment_contains="dormitory.code") == {
        "true": True,
        "false": True,
        "unknown": True,
    }
    assert "unknown" in _hits_by_outcome(q_full, _WP, fragment_contains="region.code")


async def test_3vl_self_left_join_must_not_pollute_left_table_nullability(dorm_db: TestDB) -> None:
    root = await dorm_db.one(
        pgd.insert(Region).values(Region(code="WORLD", name="World")).returning(Region)
    )
    await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="AFR", name="Africa", parent_region_id=root.region_id))
        .returning(Region)
    )
    parent = Region.alias("parent")
    q = await _run_cov(
        dorm_db,
        pgd.select(Region)
        .left_join(parent, on=Region.parent_region_id == parent.region_id)
        .columns(Region.code, parent.code)
        .where(Region.code == "AFR"),
        count=1,
        hits=((_WP, {"true": True, "false": True}),),
    )
    assert "unknown" not in _hits_by_outcome(q, _WP)


async def test_3vl_rollup_cube_grouping_sets_nullify_not_null_columns(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("s1@savanna.org", species=Species.SAVANNA, tier=LoyaltyTier.CALF),
                _guest("s2@savanna.org", species=Species.FOREST, tier=LoyaltyTier.GOLD),
            ],
        )
        .returning(Guest.guest_id)
    )
    expected_hp = ((_HP, {"true": True, "false": True, "unknown": True}),)
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.species_type_id, pgd.fn.count())
        .group_by(pgd.fn.rollup(Guest.species_type_id))
        .having(Guest.species_type_id == Species.SAVANNA),
        count=1,
        hits=expected_hp,
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pgd.fn.count())
        .group_by(pgd.fn.cube(Guest.species_type_id, Guest.loyalty_tier_type_id))
        .having(Guest.loyalty_tier_type_id == LoyaltyTier.CALF),
        hits=expected_hp,
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.species_type_id, pgd.fn.count())
        .group_by(pgd.fn.grouping_sets((Guest.species_type_id,), ()))
        .having(Guest.species_type_id == Species.SAVANNA),
        hits=expected_hp,
    )


async def test_3vl_grouping_sets_always_present_not_null_col_no_impossible_unknown(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                _guest("g1@savanna.org", species=Species.SAVANNA, tier=LoyaltyTier.CALF),
                _guest("g2@savanna.org", species=Species.FOREST, tier=LoyaltyTier.GOLD),
            ],
        )
        .returning(Guest.guest_id)
    )
    q = await _run_cov(
        dorm_db,
        pgd.select(Guest)
        .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pgd.fn.count())
        .group_by(
            pgd.fn.grouping_sets(
                (Guest.species_type_id,), (Guest.species_type_id, Guest.loyalty_tier_type_id)
            )
        )
        .having(Guest.species_type_id == Species.SAVANNA),
    )
    assert "unknown" not in _hits_by_outcome(q, _HP)


async def test_3vl_concat_ws_nullable_separator_emits_unknown(dorm_db: TestDB) -> None:
    await dorm_db.one(pgd.insert(Guest).values(_guest("cw@savanna.org")).returning(Guest))
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(
            pgd.func("concat_ws", Guest.phone, Guest.first_name, Guest.last_name, returns=str)
            == "x"
        ),
        rows=[],
        hits=((_WP, {"true": False, "false": False, "unknown": True}),),
    )


async def test_3vl_subquery_inside_compound_where_loses_not_null_metadata(dorm_db: TestDB) -> None:
    await dorm_db.one(pgd.insert(Dormitory).values(_dorm("LIS")).returning(Dormitory))
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("sqnn@savanna.org", peanut_points=10)).returning(Guest)
    )
    subq = pgd.select(Dormitory).where(Dormitory.code == "LIS")
    q = await _run_cov(
        dorm_db, pgd.select(Guest).where((Guest.peanut_points > 0) & pgd.exists(subq)), count=1
    )
    assert "unknown" not in _hits_by_outcome(q, _WP, fragment_exact="code = $1")


async def test_3vl_range_lower_upper_and_null_returning_builtins(dorm_db: TestDB) -> None:
    dorm = await dorm_db.one(pgd.insert(Dormitory).values(_dorm("RNG")).returning(Dormitory))
    guest = await dorm_db.one(pgd.insert(Guest).values(_guest("rng@savanna.org")).returning(Guest))
    await dorm_db.all(
        pgd.insert(Booking)
        .values(
            [
                _booking(
                    dorm.dormitory_id,
                    guest.guest_id,
                    "BK-EMPTY-1",
                    stay=pgd.types.Range(empty=True),
                ),
                _booking(
                    dorm.dormitory_id,
                    guest.guest_id,
                    "BK-BOUND-1",
                    stay=pgd.types.Range(lower=date(2025, 6, 1), upper=date(2025, 6, 5)),
                ),
            ],
        )
        .returning(Booking.booking_id)
    )
    await _run_cov(
        dorm_db,
        pgd.select(Booking).where(pgd.func("lower", Booking.stay, returns=date) > date(2025, 1, 1)),
        count=1,
        hits=((_WP, {"true": True, "false": False, "unknown": True}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Booking).columns(
            pgd.fn.coalesce(
                pgd.func("lower", Booking.stay, returns=date),
                pgd.func("upper", Booking.stay, returns=date),
            )
        ),
        hits=((SqlBranchKind.COALESCE_ARG, {"arg[0]": True, "arg[1]": False, "all_null": True}),),
    )
    await _run_cov(
        dorm_db,
        pgd.select(Guest).where(pgd.func("substring", Guest.first_name, "zzz", returns=str) == "x"),
        rows=[],
        hits=((_WP, {"true": False, "false": False, "unknown": True}),),
    )
    q_xid = await _run_cov(
        dorm_db,
        pgd.update(Guest)
        .set(peanut_points=25)
        .where(Guest.guest_id == guest.guest_id)
        .returning(
            pgd.case(
                (pgd.func("pg_current_xact_id_if_assigned").is_not_null(), pgd.lit("assigned")),
                else_=pgd.lit("none"),
            )
        ),
        rows=[("assigned",)],
    )
    assert q_xid.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"
