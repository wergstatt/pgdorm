"""Live PostgreSQL 19 + PgBouncer integration tests for structural SQL AST branch coverage."""

from datetime import date
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    SqlBranchKind,
    SqlCoverageConfig,
    TestDB,
    assert_rls_coverage,
    sql_coverage,
)
from tests.integration.testing._branch_helpers import _dorm, _guest, _room
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    Guest,
    MaintenanceTask,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
)

_THIS_FILE = str(Path(__file__).resolve())


async def test_schema_side_check_exclude_and_rls_coverage_live(
    dorm_db: TestDB, pg_db: TestDB
) -> None:
    import _variants as variants_mod
    from tests.test_support.model_fixtures import ScheduleBooking, ScheduleSlot
    from tests.test_support.rbac_fixtures import (
        APP_ROLE,
        APP_ROLE_GRANTS,
        CURRENT_TENANT,
        Document,
        Member,
        Workspace,
    )

    dorm = await dorm_db.insert(_dorm("D-CHK"))
    for sources_cfg in (SqlCoverageConfig(), SqlCoverageConfig(sources=("examples/schema",))):
        tag = "C-101" if not sources_cfg.sources else "C-102"
        with sql_coverage(sources_cfg) as cov_chk:
            await dorm_db.insert(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number=tag,
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_weight_kg=1000,
                    max_guests=4,
                )
            )
            with pytest.raises(pgd.errors.CheckViolationError):
                await dorm_db.insert(
                    Room(
                        dormitory_id=dorm.dormitory_id,
                        number=f"B-{tag}",
                        floor=1,
                        room_category_type_id=RoomCategory.BUNK,
                        max_weight_kg=100,
                        max_guests=4,
                    )
                )
        rep = cov_chk.report()
        chk_entries = [q for q in rep.queries if (q.op_tag or "").startswith("schema_check:")]
        assert len(chk_entries) == (2 if not sources_cfg.sources else len(rep.queries))
        wchk = next(q for q in chk_entries if "max_weight_kg" in q.branches[0].sql_fragment)
        assert wchk.covered_count == wchk.total_count == 2

    await pg_db.create_all(ScheduleSlot, ScheduleBooking)
    stay = pgd.types.Range(date(2026, 6, 1), date(2026, 6, 5))
    await pg_db.insert(ScheduleSlot(resource_id=1, during=stay))
    with sql_coverage() as cov_ex:
        await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=True))
        await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=False))
        with pytest.raises(pgd.errors.ExclusionViolationError):
            await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=True))
    ex_entries = [
        q for q in cov_ex.report().queries if (q.op_tag or "").startswith("schema_exclude:")
    ]
    assert len(ex_entries) == 1
    assert ex_entries[0].covered_count == ex_entries[0].total_count == 3

    await pg_db.create_all(
        pgd.Registry(Workspace, Member, Document, roles={APP_ROLE: APP_ROLE_GRANTS})
    )
    ws1, ws2 = (
        await pg_db.insert(Workspace(slug="savanna")),
        await pg_db.insert(Workspace(slug="forest")),
    )
    scoped = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws1.workspace_id})
    with sql_coverage() as cov_rls:
        await scoped.insert(Document(workspace_id=ws1.workspace_id, is_public=True, title="OK"))
        with pytest.raises(pgd.errors.InsufficientPrivilegeError):
            await scoped.insert(
                Document(workspace_id=ws2.workspace_id, is_public=False, title="Denied")
            )
    wc_entries = [
        q
        for q in cov_rls.report().queries
        if (q.op_tag or "").startswith("schema_policy_with_check:")
    ]
    assert len(wc_entries) == 1
    assert wc_entries[0].covered_count == wc_entries[0].total_count == 2

    with pytest.raises(AssertionError, match="filtered_out"):
        await assert_rls_coverage(
            pg_db,
            Document,
            role=APP_ROLE,
            local_settings={CURRENT_TENANT: ws1.workspace_id},
            policies=("workspace_select",),
        )
    await pg_db.insert(Document(workspace_id=ws2.workspace_id, is_public=False, title="Private"))
    rls_rep = await assert_rls_coverage(
        pg_db,
        Document,
        role=APP_ROLE,
        local_settings={CURRENT_TENANT: ws1.workspace_id},
        policies=("workspace_select",),
    )
    assert (rls_rep.coverage_pct, rls_rep.total_branches) == (100.0, 2)
    with pytest.raises(ValueError, match="No RLS USING policies"):
        await assert_rls_coverage(
            pg_db, Document, role=pgd.Role("unknown_role"), policies=("workspace_restrictive",)
        )

    await pg_db.create_all(Region, Dormitory, RoomCategoryType, variants_mod.Step2.Room)
    d_gen = await pg_db.insert(_dorm("D-GEN"))
    for num, wt, fl in (("G-LIGHT", 2500, 1), ("G-HEAVY", 7000, 2)):
        await pg_db.insert(
            variants_mod.Step2.Room(
                dormitory_id=d_gen.dormitory_id,
                number=num,
                floor=fl,
                room_category_type_id=RoomCategory.BUNK,
                max_weight_kg=wt,
                max_guests=2,
            )
        )
    with sql_coverage() as cov_gen:
        assert len(await pg_db.all(pgd.select(variants_mod.Step2.Room))) == 2
        with pytest.raises(pgd.errors.PostgresError):
            await pg_db.json(
                pgd.select(variants_mod.Step2.Room).where(
                    (variants_mod.Step2.Room.max_weight_kg / pgd.lit(0)) > 0
                )
            )
    gen_entries = [
        q for q in cov_gen.report().queries if (q.op_tag or "").startswith("schema_generated:")
    ]
    assert len(gen_entries) == 1
    assert gen_entries[0].covered_count == gen_entries[0].total_count == 2


async def test_greatest_least_and_strict_profile_live(dorm_db: TestDB) -> None:
    d1, _ = await dorm_db.all(
        pgd.insert_many(Dormitory, [_dorm("D-STR1"), _dorm("D-STR2")]).returning(Dormitory)
    )
    await dorm_db.insert(_room(d1.dormitory_id, "S-101"))
    await dorm_db.insert_many(
        [
            _guest("strict-1@savanna.org", country="PT", peanut_points=5),
            _guest("strict-2@savanna.org", country="PT", peanut_points=100),
        ]
    )
    q_gl = (
        pgd.select(Guest)
        .columns(
            pgd.fn.greatest(Guest.peanut_points, pgd.lit(20)).alias("hi"),
            pgd.fn.least(Guest.peanut_points, pgd.lit(20)).alias("lo"),
        )
        .tag("strict.gl")
    )
    q_inner = pgd.select(Dormitory).join(Room).tag("strict.inner")
    q_lim = pgd.select(Guest).order_by(Guest.guest_id.asc()).limit(1).tag("strict.limit")
    q_dist = pgd.select(Guest).columns(Guest.country).distinct().tag("strict.distinct")
    q_any = pgd.select(Guest).where(Guest.country.in_any(["PT", "KE"])).tag("strict.any")
    with sql_coverage() as cov_def, sql_coverage(SqlCoverageConfig(strict=True)) as cov_str:
        for stmt in (
            q_gl,
            q_inner,
            q_lim,
            q_dist,
            q_any,
            pgd.select(Guest).where(Guest.country.in_any([])).tag("strict.any"),
        ):
            await dorm_db.all(stmt)
    rep_def, rep_str = cov_def.report(), cov_str.report()
    assert rep_def.probe_error_queries == ()
    assert rep_str.probe_error_queries == ()
    def_t, str_t = {q.op_tag: q for q in rep_def.queries}, {q.op_tag: q for q in rep_str.queries}
    assert def_t["strict.gl"].covered_count == def_t["strict.gl"].total_count == 4
    assert (
        def_t["strict.inner"].total_count,
        def_t["strict.limit"].total_count,
        def_t["strict.distinct"].total_count,
    ) == (0, 0, 0)
    for tag, kind in (
        ("strict.inner", SqlBranchKind.JOIN_MATCH),
        ("strict.limit", SqlBranchKind.LIMIT_OFFSET),
        ("strict.distinct", SqlBranchKind.DISTINCT_OUTCOME),
        ("strict.any", SqlBranchKind.ARRAY_PRED_OUTCOME),
    ):
        assert kind in {b.kind for b in str_t[tag].covered_branches}


async def test_prepared_query_executed_vs_unexecuted_live(dorm_db: TestDB) -> None:
    await dorm_db.insert(_guest("prep-live@savanna.org", country="PT", peanut_points=25))
    q_used = pgd.prepare(
        lambda c: pgd.select(Guest).where(Guest.country == c).tag("prep.live.used")
    )
    q_dead = pgd.prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("prep.live.dead")
    )
    with sql_coverage(
        SqlCoverageConfig(sources=(_THIS_FILE,), include_unexecuted_prepared=True)
    ) as cov:
        assert len(await dorm_db.all(q_used.bind("PT"))) == 1
    by_tag = {q.op_tag: q for q in cov.report().queries}
    assert by_tag["prep.live.used"].executions == 1
    d = by_tag["prep.live.dead"]
    assert (d.executions, d.covered_count, d.total_count) == (0, 0, 2)
    del q_dead


async def test_saturation_skips_redundant_probes_unless_exact_counts(dorm_db: TestDB) -> None:
    await dorm_db.insert_many(
        [
            _guest("sat-1@savanna.org", peanut_points=10),
            _guest("sat-2@savanna.org", peanut_points=90),
        ]
    )
    q = pgd.select(Guest).where(Guest.peanut_points > 50).tag("sat.q")
    with sql_coverage() as cov_fast:
        for _ in range(4):
            await dorm_db.all(q)
    qf = next(i for i in cov_fast.report().queries if i.op_tag == "sat.q")
    assert (qf.executions, qf.covered_count, qf.total_count, qf.hit_counts) == (4, 2, 2, (1, 1))

    with sql_coverage(SqlCoverageConfig(exact_counts=True)) as cov_exact:
        for _ in range(4):
            await dorm_db.all(q)
    qe = next(i for i in cov_exact.report().queries if i.op_tag == "sat.q")
    assert (qe.executions, qe.hit_counts) == (4, (4, 4))

    dorm = await dorm_db.insert(_dorm("D-SAT"))
    room = await dorm_db.insert(_room(dorm.dormitory_id, "S-101"))
    await dorm_db.insert_many(
        [
            CleaningTask(room_id=room.room_id, summary="Clean", done=False),
            CleaningTask(room_id=room.room_id, summary="Done", done=True),
        ]
    )
    await dorm_db.insert(MaintenanceTask(room_id=room.room_id, summary="Fix", done=False))
    q_prep = pgd.prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("sat.p")
    )
    q_sti = pgd.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sat.sti")
    with sql_coverage() as cov_more:
        for _ in range(2):
            await dorm_db.all(q_sti)
            await dorm_db.all(q_prep.bind(50))
    bm = {i.op_tag: i for i in cov_more.report().queries}
    assert (
        bm["sat.sti"].executions,
        bm["sat.p"].executions,
        bm["table_filter:ops.task:sti_discriminator"].executions,
    ) == (2, 2, 2)

    with sql_coverage(SqlCoverageConfig(exact_counts=True)) as cov_sti_exact:
        for _ in range(2):
            await dorm_db.all(q_sti)
    assert any(
        i.op_tag == "table_filter:ops.task:sti_discriminator" and i.executions == 2
        for i in cov_sti_exact.report().queries
    )
