"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

from datetime import date

import pgdorm as pgd
from pgdorm.testing import SqlBranchKind, TestDB, sql_coverage
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _single_query,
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
    Species,
)


async def test_3vl_nullable_vs_not_null_columns(dorm_db: TestDB) -> None:
    await dorm_db.all(
        pgd.insert_many(
            Guest,
            [
                _guest("a@savanna.org", phone=None, peanut_points=10),
                _guest("b@savanna.org", phone=None, peanut_points=80),
            ],
        ).returning(Guest.guest_id)
    )

    # NOT NULL column must emit strictly 2-valued outcomes (no `unknown`).
    with sql_coverage() as cov_nn:
        rows = await dorm_db.all(pgd.select(Guest).where(Guest.peanut_points > 50))
    assert len(rows) == 1
    q_nn = _single_query(cov_nn)
    assert q_nn.probe_errors == ()
    assert _hits_by_outcome(q_nn, SqlBranchKind.WHERE_PREDICATE) == {"true": True, "false": True}

    # Nullable column with NULL-only rows must hit ONLY `unknown`, never `true` or `false`.
    with sql_coverage() as cov_null_only:
        rows = await dorm_db.all(pgd.select(Guest).where(Guest.phone == "555-0100"))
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
        pgd.insert_many(
            Guest,
            [
                _guest("c@savanna.org", phone="555-0100", peanut_points=20),
                _guest("d@savanna.org", phone="555-9999", peanut_points=30),
            ],
        ).returning(Guest.guest_id)
    )
    with sql_coverage() as cov_all3:
        rows = await dorm_db.all(pgd.select(Guest).where(Guest.phone == "555-0100"))
    assert len(rows) == 1
    q_all3 = _single_query(cov_all3)
    assert _hits_by_outcome(q_all3, SqlBranchKind.WHERE_PREDICATE) == {
        "true": True,
        "false": True,
        "unknown": True,
    }

    # IS DISTINCT FROM on a nullable column is always 2-valued (no `unknown`).
    with sql_coverage() as cov_2vl:
        await dorm_db.all(pgd.select(Guest).where(Guest.phone.is_distinct_from("555-0100")))
    q_2vl = _single_query(cov_2vl)
    assert _hits_by_outcome(q_2vl, SqlBranchKind.WHERE_PREDICATE) == {"true": True, "false": True}


async def test_3vl_outer_joins_nullify_not_null_columns(dorm_db: TestDB) -> None:
    reg_a, _reg_empty = await dorm_db.all(
        pgd.insert_many(
            Region,
            [Region(code="AFR", name="Africa"), Region(code="ANT", name="Antarctica")],
        ).returning(Region)
    )
    dorm_with_room, _dorm_empty = await dorm_db.all(
        pgd.insert_many(
            Dormitory,
            [_dorm("D1", region_id=reg_a.region_id), _dorm("D2", region_id=None)],
        ).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(dorm_with_room.dormitory_id, "101", floor=2)).returning(Room)
    )

    # LEFT JOIN nullifies right-table NOT NULL column `Room.floor`.
    with sql_coverage() as cov_left:
        rows = await dorm_db.all(
            pgd.select(Dormitory)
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
            pgd.select(Room)
            .join(Dormitory, kind=pgd.enums.JoinKind.RIGHT)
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
            pgd.select(Dormitory)
            .join(Region, kind=pgd.enums.JoinKind.FULL)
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
        pgd.insert(Region).values(Region(code="WORLD", name="World")).returning(Region)
    )
    await dorm_db.one(
        pgd.insert(Region)
        .values(Region(code="AFR", name="Africa", parent_region_id=root.region_id))
        .returning(Region)
    )

    parent = Region.alias("parent")
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Region)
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
        pgd.insert_many(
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
            pgd.select(Guest)
            .columns(Guest.species_type_id, pgd.count())
            .group_by(pgd.rollup(Guest.species_type_id))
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
            pgd.select(Guest)
            .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pgd.count())
            .group_by(pgd.cube(Guest.species_type_id, Guest.loyalty_tier_type_id))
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
            pgd.select(Guest)
            .columns(Guest.species_type_id, pgd.count())
            .group_by(pgd.grouping_sets((Guest.species_type_id,), ()))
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
        pgd.insert_many(
            Guest,
            [
                _guest("g1@savanna.org", species=Species.SAVANNA, tier=LoyaltyTier.CALF),
                _guest("g2@savanna.org", species=Species.FOREST, tier=LoyaltyTier.GOLD),
            ],
        ).returning(Guest.guest_id)
    )

    with sql_coverage() as cov:
        await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.species_type_id, Guest.loyalty_tier_type_id, pgd.count())
            .group_by(
                pgd.grouping_sets(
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
        pgd.insert(Guest).values(_guest("cw@savanna.org", phone=None)).returning(Guest)
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest).where(
                pgd.func("concat_ws", Guest.phone, Guest.first_name, Guest.last_name, returns=str)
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
    await dorm_db.one(pgd.insert(Dormitory).values(_dorm("LIS")).returning(Dormitory))
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("sqnn@savanna.org", peanut_points=10)).returning(Guest)
    )

    subq = pgd.select(Dormitory).where(Dormitory.code == "LIS")
    with sql_coverage() as cov:
        rows = await dorm_db.all(
            pgd.select(Guest).where((Guest.peanut_points > 0) & pgd.exists(subq))
        )
    assert len(rows) == 1
    q = _single_query(cov)
    assert q.probe_errors == ()
    # `Dormitory.code` is NOT NULL in schema -> subquery predicate must NOT emit `unknown`.
    sub_hits = _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE, fragment_exact="code = $1")
    assert "unknown" not in sub_hits


async def test_3vl_range_lower_upper_and_null_returning_builtins(dorm_db: TestDB) -> None:
    dorm = await dorm_db.one(pgd.insert(Dormitory).values(_dorm("RNG")).returning(Dormitory))
    guest = await dorm_db.one(
        pgd.insert(Guest).values(_guest("rng@savanna.org", first_name="Jumbo")).returning(Guest)
    )
    await dorm_db.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guest.guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    booking_channel_type_id=BookingChannel.DIRECT,
                    stay=pgd.Range(empty=True),
                    reference_code="BK-EMPTY-1",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=guest.guest_id,
                    booking_status_type_id=BookingStatus.CONFIRMED,
                    booking_channel_type_id=BookingChannel.DIRECT,
                    stay=pgd.Range(lower=date(2025, 6, 1), upper=date(2025, 6, 5)),
                    reference_code="BK-BOUND-1",
                ),
            ],
        ).returning(Booking.booking_id)
    )

    # lower(NOT NULL range col) returns NULL on 'empty' -> must emit and hit `unknown`.
    with sql_coverage() as cov_range:
        rows = await dorm_db.all(
            pgd.select(Booking).where(
                pgd.func("lower", Booking.stay, returns=date) > date(2025, 1, 1)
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
            pgd.select(Booking).columns(
                pgd.coalesce(
                    pgd.func("lower", Booking.stay, returns=date),
                    pgd.func("upper", Booking.stay, returns=date),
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
            pgd.select(Guest).where(
                pgd.func("substring", Guest.first_name, "zzz", returns=str) == "x"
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
            pgd.update(Guest)
            .set(peanut_points=25)
            .where(Guest.guest_id == guest.guest_id)
            .returning(
                pgd.case(
                    (pgd.func("pg_current_xact_id_if_assigned").is_not_null(), pgd.lit("assigned")),
                    else_=pgd.lit("none"),
                )
            )
        )
    assert xid_rows == [("assigned",)]
    q_xid = _single_query(cov_xid)
    assert q_xid.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"
    assert q_xid.probe_errors == ()
