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
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    Guest,
    MaintenanceTask,
    Room,
    RoomCategory,
    Species,
)

_THIS_FILE = str(Path(__file__).resolve())


async def test_schema_side_check_exclude_and_rls_coverage_live(
    dorm_db: TestDB,
    pg_db: TestDB,
) -> None:
    from tests.test_support.model_fixtures import ScheduleBooking, ScheduleSlot
    from tests.test_support.rbac_fixtures import (
        APP_ROLE,
        CURRENT_TENANT,
        Document,
        Member,
        Workspace,
    )

    # 1. Check.expr on Room (passed + violated via CheckViolationError).
    dorm = await dorm_db.insert(
        Dormitory(
            code="D-CHK",
            name="Check Hall",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    with sql_coverage() as cov_chk:
        await dorm_db.insert(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="C-101",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_weight_kg=1000,
                max_guests=4,
            )
        )
        with pytest.raises(pgd.CheckViolationError):
            await dorm_db.insert(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="C-BAD",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_weight_kg=100,
                    max_guests=4,
                )
            )
    chk_report = cov_chk.report()
    chk_entries = [q for q in chk_report.queries if (q.op_tag or "").startswith("schema_check:")]
    assert len(chk_entries) == 2
    weight_chk = next(q for q in chk_entries if "max_weight_kg" in q.branches[0].sql_fragment)
    assert weight_chk.covered_count == weight_chk.total_count == 2

    # 1b. Filtered sources pointing only at the table module still record schema_check outcomes
    #     from test-side DML without leaking the test's INSERT query into the report.
    with sql_coverage(SqlCoverageConfig(sources=("examples/schema",))) as cov_src:
        await dorm_db.insert(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="C-102",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_weight_kg=1000,
                max_guests=4,
            )
        )
        with pytest.raises(pgd.CheckViolationError):
            await dorm_db.insert(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="C-BAD-2",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_weight_kg=100,
                    max_guests=4,
                )
            )
    src_report = cov_src.report()
    assert all((q.op_tag or "").startswith("schema_check:") for q in src_report.queries)
    src_weight = next(
        q for q in src_report.queries if "max_weight_kg" in q.branches[0].sql_fragment
    )
    assert src_weight.covered_count == src_weight.total_count == 2

    # 2. Exclude.where_expr on ScheduleBooking (checked + exempt + ExclusionViolationError 23P01).
    await pg_db.create_all(ScheduleSlot, ScheduleBooking)
    stay = pgd.Range(date(2026, 6, 1), date(2026, 6, 5))
    await pg_db.insert(ScheduleSlot(resource_id=1, during=stay))
    with sql_coverage() as cov_ex:
        await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=True))
        await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=False))
        with pytest.raises(pgd.ExclusionViolationError):
            await pg_db.insert(ScheduleBooking(resource_id=1, during=stay, confirmed=True))
    ex_entries = [
        q for q in cov_ex.report().queries if (q.op_tag or "").startswith("schema_exclude:")
    ]
    assert len(ex_entries) == 1
    assert ex_entries[0].covered_count == ex_entries[0].total_count == 3

    # 3. Policy.with_check_expr live inside ScopedPool + assert_rls_coverage for Policy.using_expr.
    rls_reg = pgd.Registry(Workspace, Member, Document, roles=(APP_ROLE,))
    await pg_db.create_all(rls_reg)
    ws1 = await pg_db.insert(Workspace(slug="savanna"))
    ws2 = await pg_db.insert(Workspace(slug="forest"))
    scoped = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws1.workspace_id})

    with sql_coverage() as cov_rls:
        await scoped.insert(Document(workspace_id=ws1.workspace_id, is_public=True, title="OK"))
        with pytest.raises(pgd.InsufficientPrivilegeError):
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

    # Only ws1 public row exists -> assert_rls_coverage detects missing filtered_out branch.
    with pytest.raises(AssertionError, match="filtered_out"):
        await assert_rls_coverage(
            pg_db,
            Document,
            role=APP_ROLE,
            local_settings={CURRENT_TENANT: ws1.workspace_id},
            policies=("workspace_select",),
        )
    # Insert a private row in ws2 -> both allowed and filtered_out are now covered (no RESET ROLE).
    await pg_db.insert(Document(workspace_id=ws2.workspace_id, is_public=False, title="Private"))
    rls_report = await assert_rls_coverage(
        pg_db,
        Document,
        role=APP_ROLE,
        local_settings={CURRENT_TENANT: ws1.workspace_id},
        policies=("workspace_select",),
    )
    assert rls_report.coverage_pct == 100.0
    assert rls_report.total_branches == 2

    with pytest.raises(ValueError, match="No RLS USING policies"):
        await assert_rls_coverage(
            pg_db, Document, role=pgd.Role("unknown_role"), policies=("workspace_restrictive",)
        )

    # 4. Branching Generated.expr on Step2.Room (heavy_duty := max_weight_kg >= 6000) + json error.
    import _variants as variants_mod
    from tests.test_support.dorm import Region, RoomCategoryType

    await pg_db.create_all(Region, Dormitory, RoomCategoryType, variants_mod.Step2.Room)
    d_gen = await pg_db.insert(
        Dormitory(
            code="D-GEN",
            name="Gen Hall",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    await pg_db.insert(
        variants_mod.Step2.Room(
            dormitory_id=d_gen.dormitory_id,
            number="G-LIGHT",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=2500,
            max_guests=2,
        )
    )
    await pg_db.insert(
        variants_mod.Step2.Room(
            dormitory_id=d_gen.dormitory_id,
            number="G-HEAVY",
            floor=2,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=7000,
            max_guests=2,
        )
    )
    with sql_coverage() as cov_gen:
        gen_rows = await pg_db.all(pgd.select(variants_mod.Step2.Room))
        assert len(gen_rows) == 2
        with pytest.raises(pgd.PostgresError):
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
    d1 = await dorm_db.insert(
        Dormitory(
            code="D-STR1",
            name="Strict One",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    await dorm_db.insert(
        Dormitory(
            code="D-STR2",
            name="Strict Two",
            city="Berlin",
            country="DE",
            timezone="Europe/Berlin",
            opened_on=date(2025, 1, 1),
        )
    )
    await dorm_db.insert(
        Room(
            dormitory_id=d1.dormitory_id,
            number="S-101",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=2000,
            max_guests=2,
        )
    )
    await dorm_db.insert(
        Guest(
            email="strict-1@savanna.org",
            first_name="Low",
            last_name="Points",
            species_type_id=Species.SAVANNA,
            country="PT",
            peanut_points=5,
        )
    )
    await dorm_db.insert(
        Guest(
            email="strict-2@savanna.org",
            first_name="High",
            last_name="Points",
            species_type_id=Species.SAVANNA,
            country="PT",
            peanut_points=100,
        )
    )

    q_gl = (
        pgd.select(Guest)
        .columns(
            pgd.greatest(Guest.peanut_points, pgd.lit(20)).alias("hi"),
            pgd.least(Guest.peanut_points, pgd.lit(20)).alias("lo"),
        )
        .tag("strict.gl")
    )
    q_inner = pgd.select(Dormitory).join(Room).tag("strict.inner")
    q_lim = pgd.select(Guest).order_by(Guest.guest_id.asc()).limit(1).tag("strict.limit")
    q_dist = pgd.select(Guest).columns(Guest.country).distinct().tag("strict.distinct")
    q_any = pgd.select(Guest).where(Guest.country.in_any(["PT", "KE"])).tag("strict.any")

    with (
        sql_coverage() as cov_default,
        sql_coverage(SqlCoverageConfig(strict=True)) as cov_strict,
    ):
        await dorm_db.all(q_gl)
        await dorm_db.all(q_inner)
        await dorm_db.all(q_lim)
        await dorm_db.all(q_dist)
        await dorm_db.all(q_any)
        await dorm_db.all(pgd.select(Guest).where(Guest.country.in_any([])).tag("strict.any"))

    rep_def = cov_default.report()
    rep_str = cov_strict.report()
    assert rep_def.probe_error_queries == ()
    assert rep_str.probe_error_queries == ()

    def_tags = {q.op_tag: q for q in rep_def.queries}
    str_tags = {q.op_tag: q for q in rep_str.queries}

    assert def_tags["strict.gl"].covered_count == def_tags["strict.gl"].total_count == 4
    assert def_tags["strict.inner"].total_count == 0
    assert def_tags["strict.limit"].total_count == 0
    assert def_tags["strict.distinct"].total_count == 0

    assert SqlBranchKind.JOIN_MATCH in {b.kind for b in str_tags["strict.inner"].covered_branches}
    assert SqlBranchKind.LIMIT_OFFSET in {b.kind for b in str_tags["strict.limit"].covered_branches}
    assert SqlBranchKind.DISTINCT_OUTCOME in {
        b.kind for b in str_tags["strict.distinct"].covered_branches
    }
    assert SqlBranchKind.ARRAY_PRED_OUTCOME in {
        b.kind for b in str_tags["strict.any"].covered_branches
    }


async def test_prepared_query_executed_vs_unexecuted_live(dorm_db: TestDB) -> None:
    await dorm_db.insert(
        Guest(
            email="prep-live@savanna.org",
            first_name="Prep",
            last_name="Live",
            species_type_id=Species.SAVANNA,
            country="PT",
            peanut_points=25,
        )
    )
    q_used = pgd.prepare(
        lambda c: pgd.select(Guest).where(Guest.country == c).tag("prep.live.used")
    )
    q_dead = pgd.prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("prep.live.dead")
    )
    with sql_coverage(
        SqlCoverageConfig(sources=(_THIS_FILE,), include_unexecuted_prepared=True)
    ) as cov:
        rows = await dorm_db.all(q_used.bind("PT"))
        assert len(rows) == 1

    report = cov.report()
    used_entries = [q for q in report.queries if q.op_tag == "prep.live.used"]
    dead_entries = [q for q in report.queries if q.op_tag == "prep.live.dead"]
    # Executed PreparedQuery must NOT emit a ghost 0-exec entry despite search_path differences.
    assert len(used_entries) == 1
    assert used_entries[0].executions == 1
    assert len(dead_entries) == 1
    assert dead_entries[0].executions == 0
    assert dead_entries[0].covered_count == 0
    assert dead_entries[0].total_count == 2
    del q_dead


async def test_saturation_skips_redundant_probes_unless_exact_counts(dorm_db: TestDB) -> None:
    await dorm_db.insert(
        Guest(
            email="sat-1@savanna.org",
            first_name="Sat",
            last_name="One",
            species_type_id=Species.SAVANNA,
            peanut_points=10,
        )
    )
    await dorm_db.insert(
        Guest(
            email="sat-2@savanna.org",
            first_name="Sat",
            last_name="Two",
            species_type_id=Species.SAVANNA,
            peanut_points=90,
        )
    )
    q = pgd.select(Guest).where(Guest.peanut_points > 50).tag("sat.q")

    # 1. Default exact_counts=False: saturates on exec 1 and skips shadow probes on runs 2-4.
    with sql_coverage() as cov_fast:
        for _ in range(4):
            await dorm_db.all(q)
    rep_fast = cov_fast.report()
    q_fast = next(item for item in rep_fast.queries if item.op_tag == "sat.q")
    assert q_fast.executions == 4
    assert q_fast.covered_count == q_fast.total_count == 2
    assert q_fast.hit_counts == (1, 1)

    # 2. exact_counts=True: probes every execution so hit_counts tracks all 4 runs.
    with sql_coverage(SqlCoverageConfig(exact_counts=True)) as cov_exact:
        for _ in range(4):
            await dorm_db.all(q)
    rep_exact = cov_exact.report()
    q_exact = next(item for item in rep_exact.queries if item.op_tag == "sat.q")
    assert q_exact.executions == 4
    assert q_exact.hit_counts == (4, 4)

    # 3. PreparedQuery + STI rollup saturation paths (covers rollup_hashes and prepared tracking).
    dorm = await dorm_db.insert(
        Dormitory(
            code="D-SAT",
            name="Sat Hall",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    room = await dorm_db.insert(
        Room(
            dormitory_id=dorm.dormitory_id,
            number="S-101",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=2500,
            max_guests=2,
        )
    )
    await dorm_db.insert(CleaningTask(room_id=room.room_id, summary="Clean", done=False))
    await dorm_db.insert(CleaningTask(room_id=room.room_id, summary="Done", done=True))
    await dorm_db.insert(MaintenanceTask(room_id=room.room_id, summary="Fix", done=False))
    q_prep = pgd.prepare(
        lambda pts: pgd.select(Guest).where(Guest.peanut_points > pts).tag("sat.p")
    )
    q_sti = pgd.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sat.sti")
    with sql_coverage() as cov_more:
        # First STI run with only done=False misses nothing; second hits saturated rollup_hashes.
        await dorm_db.all(q_sti)
        await dorm_db.all(q_sti)
        # First prepared run saturates; second exercises saturated prepared exec tracking.
        await dorm_db.all(q_prep.bind(50))
        await dorm_db.all(q_prep.bind(50))
    rep_more = cov_more.report()
    by_tag_more = {item.op_tag: item for item in rep_more.queries}
    assert by_tag_more["sat.sti"].executions == 2
    assert by_tag_more["sat.p"].executions == 2
    assert by_tag_more["table_filter:ops.task:sti_discriminator"].executions == 2

    # exact_counts=True with STI query re-probes existing rollup_hashes without duplicating them.
    with sql_coverage(SqlCoverageConfig(exact_counts=True)) as cov_sti_exact:
        await dorm_db.all(q_sti)
        await dorm_db.all(q_sti)
    assert any(
        item.op_tag == "table_filter:ops.task:sti_discriminator" and item.executions == 2
        for item in cov_sti_exact.report().queries
    )
