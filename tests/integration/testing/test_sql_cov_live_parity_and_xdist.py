"""Live PostgreSQL 19 + PgBouncer integration tests for structural SQL AST branch coverage."""

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    SqlBranchKind,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    TestDB,
    inspect_coverage,
    sql_coverage,
)
from tests.test_support.dorm import (
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Guest,
    MaintenanceTask,
    Room,
    RoomCategory,
    Species,
)
from tests.test_support.factories import DormSeededEnv
from tests.test_support.fixtures import worker_db_dsn

_THIS_FILE = str(Path(__file__).resolve())


async def test_sql_coverage_static_vs_live_parity_across_executors(
    dorm_db: TestDB,
) -> None:
    from tests.test_support.dorm import Booking, MudBath

    # Seed a Dormitory Guest for SELECT, PreparedQuery, UPDATE, and aliased UPDATE parity.
    guest = await dorm_db.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="parity@savanna.org",
                first_name="Parity",
                last_name="Trunk",
                species_type_id=Species.SAVANNA,
                country="KE",
                peanut_points=15,
            )
        )
        .returning(Guest)
    )

    # Static inspect_coverage vs live SqlCoverageRecorder across all read/write executors.
    sel_q = pgd.select(Guest).where(Guest.email == guest.email)
    prep_q = pgd.prepare(lambda email: pgd.select(Guest).where(Guest.email == email))
    prep_in = pgd.prepare(lambda ids: pgd.select(Guest).where(Guest.guest_id.in_any(ids)))
    g_alias = Guest.alias("g2")
    upd_alias_q = (
        pgd.update(Booking)
        .from_(g_alias)
        .set(reference_code="PARITY")
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == guest.email))
    )
    upd_mud_q = pgd.update(MudBath).set(mud_temp_c=40).where(MudBath.bath_id == -1)
    unp_q = pgd.select_expr(pgd.func("uuidv7")).allow_unprobeable(reason="parity ack")

    static_sel = inspect_coverage(sel_q)
    static_prep_unbound = inspect_coverage(prep_q)
    static_prep_bound = inspect_coverage(prep_q.bind(email=guest.email))
    static_in_unbound = inspect_coverage(prep_in)
    static_in_bound = inspect_coverage(prep_in.bind(ids=[guest.guest_id]))
    static_upd_alias = inspect_coverage(upd_alias_q)
    static_upd_mud = inspect_coverage(upd_mud_q)
    static_unp = inspect_coverage(unp_q)

    assert static_prep_unbound.shape_hash == static_prep_bound.shape_hash == static_sel.shape_hash
    assert static_prep_unbound.branches == static_prep_bound.branches == static_sel.branches
    assert static_in_unbound.shape_hash == static_in_bound.shape_hash
    assert static_in_unbound.branches == static_in_bound.branches

    with SqlCoverageRecorder(SqlCoverageConfig(capture_probe_sql=True)) as cov:
        await dorm_db.all(sel_q)
        await dorm_db.one(prep_q.bind(email=guest.email))
        await dorm_db.all(prep_in.bind(ids=[guest.guest_id]))
        await dorm_db.json(sel_q, mode=pgd.enums.JsonMode.CLIENT)
        await dorm_db.json(sel_q, mode=pgd.enums.JsonMode.SERVER)
        async for _ in dorm_db.stream(sel_q):
            pass
        await dorm_db.get(Guest, guest.guest_id)
        await dorm_db.get(MudBath, -1)
        await dorm_db.execute(upd_alias_q)
        await dorm_db.execute(upd_mud_q)
        await dorm_db.one(unp_q)

    live_report = cov.report()
    assert live_report.probe_error_queries == ()
    by_hash = {q.shape_hash: q for q in live_report.queries}

    for static in (static_sel, static_in_bound, static_upd_alias, static_upd_mud, static_unp):
        live = by_hash[static.shape_hash]
        assert live.branches == static.branches
        assert live.is_probeable == static.is_probeable
        assert live.unprobeable_reason == static.unprobeable_reason
        assert live.unprobeable_ack_reason == static.unprobeable_ack_reason
        assert live.probe_timing == static.probe_timing


@pytest.mark.pool_mode("direct")
def test_sql_coverage_xdist_fail_closed_unprobeable_ack_live(
    pg_info: PgContainerInfo,
    dorm_seeded: DormSeededEnv,
    tmp_path: Path,
) -> None:
    test_ack = tmp_path / "test_ack_worker.py"
    test_unack = tmp_path / "test_unack_worker.py"
    dsn = worker_db_dsn(pg_info, dorm_seeded.schema)
    pool_mode = pg_info.pool_mode.value

    test_ack.write_text(
        f"""
import pgdorm as pgd

async def test_acknowledged_volatile() -> None:
    pool = await pgd.Pool.connect({dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pool_mode!r}))
    try:
        await pool.one(pgd.select_expr(pgd.func("uuidv7")).allow_unprobeable(reason="worker a ack"))
    finally:
        await pool.close()
""",
        encoding="utf-8",
    )
    test_unack.write_text(
        f"""
import pgdorm as pgd

async def test_unacknowledged_volatile() -> None:
    pool = await pgd.Pool.connect({dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pool_mode!r}))
    try:
        await pool.one(pgd.select_expr(pgd.func("uuidv7")))
    finally:
        await pool.close()
""",
        encoding="utf-8",
    )

    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n",
            "2",
            "--no-header",
            "-o",
            "addopts=-q",
            "-o",
            "asyncio_mode=auto",
            "-o",
            f"pythonpath={Path.cwd()} {Path.cwd() / 'examples'}",
            "--pgdorm-sql-cov-fail-on-unprobeable",
            str(test_ack),
            str(test_unack),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0
    assert "--pgdorm-sql-cov-fail-on-unprobeable" in res.stdout
    assert "SKIP (UNACKNOWLEDGED)" in res.stdout


async def test_shortcut_dml_and_sti_rollup_live(dorm_db: TestDB) -> None:
    dorm = await dorm_db.insert(
        Dormitory(
            code="D-ROLL",
            name="Rollup Hall",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            opened_on=date(2025, 1, 1),
        )
    )
    room = await dorm_db.insert(
        Room(
            dormitory_id=dorm.dormitory_id,
            number="R-101",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=2500,
            max_guests=2,
        )
    )
    g = await dorm_db.insert(
        Guest(
            email="rollup-guest@savanna.org",
            first_name="Ada",
            last_name="Rollup",
            species_type_id=Species.SAVANNA,
            peanut_points=10,
        )
    )
    note = await dorm_db.insert(
        FrontDeskNote(
            dormitory_id=dorm.dormitory_id,
            message="Initial note",
        )
    )
    await dorm_db.insert(CleaningTask(room_id=room.room_id, summary="Sweep floor", done=False))
    await dorm_db.insert(MaintenanceTask(room_id=room.room_id, summary="Fix tap", done=False))

    with sql_coverage() as cov:
        # 1. Shortcut update(key, Patch): only DML_MATCH branches (no redundant PK WHERE branches).
        await dorm_db.update(g.guest_id, pgd.Patch(Guest, peanut_points=99), tag="sc.upd")
        with pytest.raises(pgd.NoResultError):
            await dorm_db.update(-999, pgd.Patch(Guest, peanut_points=100), tag="sc.upd")

        # 2. update_versioned & delete_versioned: emit OPTIMISTIC_LOCK (matched + conflict).
        fresh = await dorm_db.update_versioned(note, pgd.Patch(FrontDeskNote, message="Updated"))
        with pytest.raises(pgd.OptimisticLockError):
            await dorm_db.update_versioned(note, pgd.Patch(FrontDeskNote, message="Stale"))
        assert fresh.message == "Updated"
        with pytest.raises(pgd.OptimisticLockError):
            await dorm_db.delete_versioned(note)
        await dorm_db.delete_versioned(fresh)

        # 3. STI CleaningTask rolls discriminator into a single table-scoped rollup entry.
        await dorm_db.all(
            pgd.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.q1")
        )
        await dorm_db.all(
            pgd.select(CleaningTask).where(CleaningTask.summary == "Sweep floor").tag("sti.q2")
        )

    report = cov.report()
    assert report.probe_error_queries == ()
    by_tag = {q.op_tag: q for q in report.queries}

    q_upd = by_tag["sc.upd"]
    assert {b.kind for b in q_upd.branches} == {SqlBranchKind.DML_MATCH}
    assert q_upd.covered_count == q_upd.total_count == 2

    opt_queries = [
        q
        for q in report.queries
        if any(b.kind is SqlBranchKind.OPTIMISTIC_LOCK for b in q.branches)
    ]
    assert len(opt_queries) == 2
    assert all(q.covered_count == q.total_count == 2 for q in opt_queries)

    rollup_q = by_tag["table_filter:ops.task:sti_discriminator"]
    assert rollup_q.covered_count == rollup_q.total_count == 2
    assert rollup_q.executions == 2
    assert rollup_q.callsites
    assert rollup_q.callsites[0].is_definition is True
    # Neither STI query carries redundant discriminator predicate branches locally.
    assert len(by_tag["sti.q1"].branches) == 4
    assert all(
        "task_kind_type_id" not in b.sql_fragment
        for b in by_tag["sti.q1"].branches
        if b.kind is SqlBranchKind.WHERE_PREDICATE
    )
    assert len(by_tag["sti.q2"].branches) == 4
    assert all(
        "task_kind_type_id" not in b.sql_fragment
        for b in by_tag["sti.q2"].branches
        if b.kind is SqlBranchKind.WHERE_PREDICATE
    )


async def test_dynamic_pg_proc_safe_functions_silent_and_fail_closed(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    import pgdorm.migrate as pgdm
    from tests.test_support.factories import create_dorm_schema
    from tests.test_support.onboarding import load_sql_schema

    await create_dorm_schema(pg_db)
    await pgdm.apply_ddl(pg_db, pgdm.CreateExtension(name="pg_trgm", schema="public"))
    load_sql_schema(
        pg_db,
        pg_info,
        (
            "CREATE OR REPLACE FUNCTION double_points(n bigint) "
            "RETURNS bigint LANGUAGE sql IMMUTABLE AS $$ SELECT n * 2 $$;"
            "CREATE OR REPLACE FUNCTION mixed_vol(n bigint) "
            "RETURNS bigint LANGUAGE sql IMMUTABLE AS $$ SELECT n $$;"
            "CREATE OR REPLACE FUNCTION mixed_vol(s text) "
            "RETURNS text LANGUAGE sql VOLATILE AS $$ SELECT s || clock_timestamp()::text $$;"
        ),
    )
    await pg_db.insert(
        Guest(
            email="trgm-1@savanna.org",
            first_name="Jumbo",
            last_name="Tusk",
            species_type_id=Species.SAVANNA,
            peanut_points=30,
        )
    )
    await pg_db.insert(
        Guest(
            email="trgm-2@savanna.org",
            first_name="Zebra",
            last_name="Stripe",
            species_type_id=Species.FOREST,
            peanut_points=5,
        )
    )

    trgm_q = (
        pgd.select(Guest)
        .where(pgd.func("public.similarity", Guest.first_name, "Jumbo") > 0.5)
        .tag("dyn.trgm")
    )
    udf_q = (
        pgd.select(Guest).where(pgd.func("double_points", Guest.peanut_points) > 20).tag("dyn.udf")
    )
    mixed_q = (
        pgd.select(Guest).where(pgd.func("mixed_vol", Guest.peanut_points) > 0).tag("dyn.mixed")
    )

    # Measure baseline queries_executed / RTTs outside sql_coverage (direct & PgBouncer).
    base_before = pg_db.stats()
    base_rows = await pg_db.all(trgm_q)
    base_after = pg_db.stats()
    assert len(base_rows) == 1
    base_rtt_delta = base_after.rtts_total - base_before.rtts_total
    base_q_delta = base_after.queries_executed - base_before.queries_executed

    with sql_coverage() as cov:
        stats_before = pg_db.stats()
        async with pg_db.trace() as tr:
            matched = await pg_db.all(trgm_q)
        stats_after = pg_db.stats()
        assert len(matched) == 1
        assert tr.rtts == 1
        assert stats_after.rtts_total - stats_before.rtts_total == base_rtt_delta == 1
        assert stats_after.queries_executed - stats_before.queries_executed == base_q_delta

        async with pg_db.pipeline() as pipe:
            h_udf = pipe.add(udf_q)
            h_mixed = pipe.add(mixed_q)
        assert len(h_udf.all()) == 1
        assert len(h_mixed.all()) == 2

        streamed = [row async for batch in pg_db.stream(trgm_q) for row in batch]
        assert len(streamed) == 1
        # Closing an unopened deferred stream cleans up cleanly without opening a cursor.
        unopened = pg_db.stream(trgm_q)
        await unopened.aclose()

    report = cov.report()
    assert report.probe_error_queries == ()
    by_tag = {q.op_tag: q for q in report.queries}
    assert by_tag["dyn.trgm"].is_probeable is True
    assert by_tag["dyn.trgm"].covered_count >= 2
    assert by_tag["dyn.udf"].is_probeable is True
    assert by_tag["dyn.udf"].covered_count >= 2
    assert by_tag["dyn.mixed"].is_probeable is False
    assert by_tag["dyn.mixed"].unprobeable_reason == "volatile_function:mixed_vol"
