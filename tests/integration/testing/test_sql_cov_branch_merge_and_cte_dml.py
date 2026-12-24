"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

from datetime import date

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
    Booking,
    BookingChannel,
    BookingStatus,
    Dormitory,
    Guest,
    Room,
    Species,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import TempTreeNode


async def test_dml_merge_basic_matched_and_unmatched_arms(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("m_hit@savanna.org", peanut_points=10)).returning(Guest)
    )

    def _merge(rows: list[StageGuestFeed]) -> pgt.Executable[object]:
        return (
            pgd.merge(Guest)
            .using_rows(rows)
            .on(Guest.email)
            .when_matched_update(
                peanut_points=pgd.case(
                    (Guest.peanut_points >= 50, Guest.peanut_points + 10),
                    else_=Guest.peanut_points + 1,
                )
            )
            .when_not_matched_insert(by_name=True)
            .returning(pgd.merge_action(), Guest.email)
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
        pgd.merge(Guest)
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
        .returning(pgd.case((Guest.guest_id > 0, pgd.lit("has_id")), else_=pgd.lit("none")))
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
        pgd.insert(Guest).values(_guest("mret@savanna.org", phone="555-OLD")).returning(Guest)
    )

    # `Guest.phone` does not exist on `StageGuestFeed`, so it is unambiguous in MERGE RETURNING.
    # MERGE updates `phone` from '555-OLD' -> '555-VIP'; PG RETURNING evaluates '555-VIP'
    # (`when[0]`), whereas the BeforeMain probe evaluates pre-update '555-OLD' (`else`).
    stmt = (
        pgd.merge(Guest)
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
        .when_matched_update(phone=pgd.lit("555-VIP"))
        .when_not_matched_do_nothing()
        .returning(pgd.case((Guest.phone == "555-VIP", pgd.lit("updated")), else_=pgd.lit("old")))
    )
    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert rows == [("updated",)]
    q = _single_query(cov)
    assert q.probe_errors == ()
    assert _hits_by_outcome(q, SqlBranchKind.CASE_ARM) == {"when[0]": True, "else": False}


async def test_cte_lateral_shadowing_and_correlated_subquery_coverage(dorm_db: TestDB) -> None:
    d1, _d2 = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("SH1"), _dorm("SH2")]).returning(Dormitory)
    )
    await dorm_db.one(
        pgd.insert(Room).values(_room(d1.dormitory_id, "101", floor=2)).returning(Room)
    )
    guest = await dorm_db.one(pgd.insert(Guest).values(_guest("sh@savanna.org")).returning(Guest))
    await dorm_db.one(
        pgd.insert(Booking)
        .values(
            Booking(
                dormitory_id=d1.dormitory_id,
                primary_guest_id=guest.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                booking_channel_type_id=BookingChannel.DIRECT,
                stay=pgd.Range(lower=date(2025, 7, 1), upper=date(2025, 7, 3)),
                reference_code="BK-SH-1",
            )
        )
        .returning(Booking)
    )

    # LEFT JOIN CTE named "room" omitting `room_id` wraps with `_cov_j0` instead of `room.room_id`.
    room_cte = pgd.cte("room", pgd.select(Room).columns(Room.dormitory_id, Room.floor))
    with sql_coverage() as cov_lj:
        rows = await dorm_db.all(
            pgd.select(Dormitory)
            .join_cte(
                room_cte, Dormitory.dormitory_id, "dormitory_id", kind=pgd.enums.JoinKind.LEFT
            )
            .columns(Dormitory.code, room_cte[Room.floor])
        )
    assert len(rows) == 2
    q_lj = _single_query(cov_lj)
    assert q_lj.probe_errors == ()
    assert _hits_by_outcome(q_lj, SqlBranchKind.JOIN_MATCH) == {"matched": True, "unmatched": True}

    # INNER JOIN CTE named "room" outputting NULL `floor` shadows NOT NULL Room.floor -> `unknown`.
    null_floor = pgd.nullif(Room.floor, 2).alias("floor")
    room_null_cte = pgd.cte(
        "room",
        pgd.select(Dormitory).left_join(Room).columns(Dormitory.dormitory_id, null_floor),
    )
    with sql_coverage() as cov_ij:
        rows = await dorm_db.all(
            pgd.select(Dormitory)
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
    lat_room = pgd.lateral(
        pgd.select(Room).columns(Room.dormitory_id, null_floor).limit(1),
        alias="room",
    )
    with sql_coverage() as cov_lat:
        await dorm_db.all(
            pgd.select(Dormitory)
            .join_lateral(
                lat_room,
                kind=pgd.enums.LateralJoinKind.LEFT,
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
            pgd.update(Dormitory)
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
    g_cte = pgd.cte("guest_ids", pgd.select(Guest).columns(Guest.guest_id, Guest.email))
    corr_cte_sub = pgd.select(Booking).where(Booking.primary_guest_id == g_cte[Guest.guest_id])
    with sql_coverage() as cov_corr_cte:
        cte_rows = await dorm_db.all(
            pgd.select(g_cte).columns(g_cte[Guest.email]).where(pgd.exists(corr_cte_sub))
        )
    assert cte_rows == [("sh@savanna.org",)]
    assert _single_query(cov_corr_cte).probe_errors == ()

    lat_g = pgd.lateral(pgd.select(Guest).columns(Guest.guest_id).limit(1), alias="lat_g")
    corr_lat_sub = pgd.select(Booking).where(Booking.primary_guest_id == lat_g[Guest.guest_id])
    with sql_coverage() as cov_corr_lat:
        lat_rows = await dorm_db.all(
            pgd.select(Dormitory)
            .join_lateral(lat_g, kind=pgd.enums.LateralJoinKind.LEFT)
            .columns(Dormitory.code)
            .where(pgd.exists(corr_lat_sub))
        )
    assert len(lat_rows) == 2
    assert _single_query(cov_corr_lat).probe_errors == ()


async def test_merge_not_matched_by_source_and_conditional_fallthrough_live(
    dorm_db: TestDB,
) -> None:
    await dorm_db.all(
        pgd.insert_many(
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
        pgd.merge(Guest)
        .using_rows(feed)
        .on(Guest.email)
        .when_matched_update(
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
            where=StageGuestFeed.peanut_points > 0,
        )
        .when_not_matched_insert(by_name=True)
        .when_not_matched_by_source_delete(where=Guest.peanut_points == 0)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pgd.lit(1)),
            where=Guest.peanut_points > 10,
        )
        .returning(pgd.merge_action(), Guest.email, Guest.peanut_points)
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
    gp_cte = pgd.cte(
        "gp", pgd.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_cte = pgd.with_(
        gp_cte,
        query=(
            pgd.update(TempTreeNode)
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
        pgd.update(TempTreeNode)
        .from_(gp)
        .set(parent_id=gp.parent_id)
        .where((TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id))
        .returning(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    stmt_del = (
        pgd.delete(TempTreeNode)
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
