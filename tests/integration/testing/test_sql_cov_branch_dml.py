"""Live PostgreSQL 19 branch-evaluation semantics for structural SQL AST branch coverage."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.testing import SqlBranchKind, TestDB, sql_coverage
from tests.integration.testing._branch_helpers import (
    _dorm,
    _guest,
    _hits_by_outcome,
    _room,
    _run_cov,
    _single_query,
    _stage_guest,
)
from tests.test_support.dorm import Dormitory, Guest, Room, Species, StageGuestFeed
from tests.test_support.factories import create_dorm_schema

_OC = SqlBranchKind.ON_CONFLICT_OUTCOME
_CA = SqlBranchKind.CASE_ARM
_DM = SqlBranchKind.DML_MATCH


async def test_dml_insert_on_conflict_do_update_where_and_intra_batch_dups(dorm_db: TestDB) -> None:
    def _upsert(email: str, points: int) -> pgt.Executable[object]:
        return (
            pgd.insert(Guest)
            .values(_guest(email, peanut_points=points))
            .on_conflict_do_update(
                Guest.email,
                where=Guest.peanut_points < pgd.excluded(Guest.peanut_points),
                peanut_points=pgd.case(
                    (pgd.excluded(Guest.peanut_points) >= 100, pgd.lit(100)),
                    else_=pgd.excluded(Guest.peanut_points),
                ),
            )
            .returning(Guest.peanut_points)
        )

    for points, rows, outcome, case_hits in (
        (
            50,
            [(50,)],
            {"inserted": True, "conflict_updated": False, "conflict_skipped": False},
            {"when[0]": False, "else": False},
        ),
        (
            30,
            [],
            {"inserted": False, "conflict_updated": False, "conflict_skipped": True},
            {"when[0]": False, "else": False},
        ),
        (
            80,
            [(80,)],
            {"inserted": False, "conflict_updated": True, "conflict_skipped": False},
            {"when[0]": False, "else": True},
        ),
    ):
        await _run_cov(
            dorm_db,
            _upsert("oc@savanna.org", points),
            rows=rows,
            hits=((_OC, outcome), (SqlBranchKind.WHERE_PREDICATE, {}), (_CA, case_hits)),
        )

    await _run_cov(
        dorm_db,
        pgd.insert(Guest)
        .values(
            [
                _guest("dup@savanna.org", peanut_points=1),
                _guest("dup@savanna.org", peanut_points=2),
            ],
        )
        .on_conflict_do_nothing(Guest.email)
        .returning(Guest.email),
        rows=[("dup@savanna.org",)],
        hits=((_OC, {"inserted": True, "conflicted": True}),),
    )


async def test_dml_on_conflict_where_excluded_not_null_must_not_emit_unknown(
    dorm_db: TestDB,
) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("exnn@savanna.org", peanut_points=10)).returning(Guest)
    )
    q = await _run_cov(
        dorm_db,
        pgd.insert(Guest)
        .values(_guest("exnn@savanna.org", peanut_points=50))
        .on_conflict_do_update(
            Guest.email,
            where=Guest.peanut_points < pgd.excluded(Guest.peanut_points),
            peanut_points=pgd.excluded(Guest.peanut_points),
        )
        .returning(Guest.peanut_points),
    )
    assert "unknown" not in _hits_by_outcome(q, SqlBranchKind.WHERE_PREDICATE)


@pytest.mark.parametrize(
    ("nulls_not_distinct", "expected_rows", "expected_conflicted"),
    [
        pytest.param(False, 2, False, id="nulls_distinct"),
        pytest.param(True, 1, True, id="nulls_not_distinct"),
    ],
)
async def test_dml_insert_many_null_keys_conflict_modes(
    pg_db: TestDB, nulls_not_distinct: bool, expected_rows: int, expected_conflicted: bool
) -> None:
    await create_dorm_schema(pg_db)
    suffix = "nnd" if nulls_not_distinct else "distinct"
    idx = pgdm.CreateIndex(
        table="guest",
        index=pgdm.IndexSnapshot(
            name=f"uq_guest_phone_{suffix}",
            columns=("phone",),
            unique=True,
            nulls_not_distinct=nulls_not_distinct,
        ),
    )
    for step in pgdm.compile_plan((idx,), schema="desk", title=f"add_phone_uq_{suffix}").steps:
        await pgdm.execute_step(pg_db, step)

    await _run_cov(
        pg_db,
        pgd.insert(Guest)
        .values([_guest(f"{suffix}1@savanna.org"), _guest(f"{suffix}2@savanna.org")])
        .on_conflict_do_nothing(Guest.phone)
        .returning(Guest.email),
        count=expected_rows,
        hits=((_OC, {"inserted": True, "conflicted": expected_conflicted}),),
    )


async def test_dml_insert_from_select_targetless_on_conflict_do_nothing(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("existing@savanna.org")).returning(Guest.guest_id)
    )
    cols = (
        "email",
        "first_name",
        "last_name",
        "species_type_id",
        "country",
        "loyalty_tier_type_id",
        "peanut_points",
        "marketing_opt_in",
    )
    ins_from_sel = (
        pgd.insert(Guest)
        .from_select(
            pgd.select(StageGuestFeed).columns(*(getattr(StageGuestFeed, c) for c in cols)),
            columns=tuple(getattr(Guest, c) for c in cols),
        )
        .on_conflict_do_nothing()
    )

    async with dorm_db.transaction() as tx:
        await tx.stage(StageGuestFeed, [])
        for stage_rows, expected_oc in (
            (None, {"inserted": False, "conflicted": False}),
            (
                [
                    _stage_guest("existing@savanna.org"),
                    _stage_guest(
                        "brandnew@savanna.org",
                        first_name="C",
                        last_name="D",
                        species=Species.FOREST,
                    ),
                ],
                {"inserted": True, "conflicted": True},
            ),
            (None, {"inserted": False, "conflicted": True}),
        ):
            if stage_rows is not None:
                await tx.all(
                    pgd.insert(StageGuestFeed).values(stage_rows).returning(StageGuestFeed.email)
                )
            with sql_coverage() as cov:
                await tx.execute(ins_from_sel)
            q = _single_query(cov)
            assert q.probe_errors == ()
            assert _hits_by_outcome(q, _OC) == expected_oc


async def test_dml_update_from_where_and_delete_using_where(dorm_db: TestDB) -> None:
    d1, d2 = await dorm_db.all(
        pgd.insert(Dormitory).values([_dorm("U1"), _dorm("U2")]).returning(Dormitory)
    )
    await dorm_db.all(
        pgd.insert(Room)
        .values([_room(d1.dormitory_id, "101", floor=1), _room(d2.dormitory_id, "201", floor=2)])
        .returning(Room.room_id)
    )
    await _run_cov(
        dorm_db,
        pgd.update(Room)
        .from_(Dormitory)
        .set(max_weight_kg=pgd.case((Room.floor >= 2, pgd.lit(9_000)), else_=pgd.lit(5_000)))
        .where((Room.dormitory_id == Dormitory.dormitory_id) & (Dormitory.code == "U1"))
        .returning(Room.number, Room.max_weight_kg),
        rows=[("101", 5_000)],
        hits=(
            (_DM, {"non_zero_rows": True, "zero_rows": False}),
            (_CA, {"when[0]": False, "else": True}),
        ),
    )
    for code, rows, hit in (("NOPE", [], False), ("U2", [("201",)], True)):
        await _run_cov(
            dorm_db,
            pgd.delete(Room)
            .using(Dormitory)
            .where((Room.dormitory_id == Dormitory.dormitory_id) & (Dormitory.code == code))
            .returning(Room.number),
            rows=rows,
            hits=((_DM, {"non_zero_rows": hit, "zero_rows": not hit}),),
        )


async def test_dml_update_and_insert_returning_case_track_post_values(dorm_db: TestDB) -> None:
    vip_case = pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("reg"))
    await dorm_db.one(
        pgd.insert(Guest).values(_guest("ret@savanna.org", peanut_points=10)).returning(Guest)
    )
    for stmt in (
        pgd.update(Guest)
        .set(peanut_points=100)
        .where(Guest.email == "ret@savanna.org")
        .returning(vip_case),
        pgd.insert(Guest)
        .values(_guest("insret@savanna.org", peanut_points=100))
        .returning(vip_case),
    ):
        await _run_cov(
            dorm_db, stmt, rows=[("vip",)], hits=((_CA, {"when[0]": True, "else": False}),)
        )
