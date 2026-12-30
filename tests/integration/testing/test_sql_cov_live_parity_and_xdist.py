"""Live PostgreSQL 19 + PgBouncer integration tests for structural SQL AST branch coverage."""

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
from tests.integration.testing._branch_helpers import _dorm, _guest, _room, _run_pytest_subproc
from tests.test_support.dorm import (
    Booking,
    CleaningTask,
    FrontDeskNote,
    Guest,
    MaintenanceTask,
    MudBath,
)
from tests.test_support.factories import DormSeededEnv
from tests.test_support.fixtures import worker_db_dsn


async def test_sql_coverage_static_vs_live_parity_across_executors(dorm_db: TestDB) -> None:
    guest = await dorm_db.one(
        pgd.insert(Guest)
        .values(
            _guest("parity@savanna.org", first_name="Parity", last_name="Trunk", peanut_points=15)
        )
        .returning(Guest)
    )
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

    s_sel, s_prep_u, s_prep_b = (
        inspect_coverage(sel_q),
        inspect_coverage(prep_q),
        inspect_coverage(prep_q.bind(email=guest.email)),
    )
    s_in_u, s_in_b = inspect_coverage(prep_in), inspect_coverage(prep_in.bind(ids=[guest.guest_id]))
    assert s_prep_u.shape_hash == s_prep_b.shape_hash == s_sel.shape_hash
    assert s_prep_u.branches == s_prep_b.branches == s_sel.branches
    assert (s_in_u.shape_hash, s_in_u.branches) == (s_in_b.shape_hash, s_in_b.branches)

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
    for static in (
        s_sel,
        s_in_b,
        inspect_coverage(upd_alias_q),
        inspect_coverage(upd_mud_q),
        inspect_coverage(unp_q),
    ):
        live = by_hash[static.shape_hash]
        assert (
            live.branches,
            live.is_probeable,
            live.unprobeable_reason,
            live.unprobeable_ack_reason,
            live.probe_timing,
        ) == (
            static.branches,
            static.is_probeable,
            static.unprobeable_reason,
            static.unprobeable_ack_reason,
            static.probe_timing,
        )


@pytest.mark.pool_mode("direct")
def test_sql_coverage_xdist_fail_closed_unprobeable_ack_live(
    pg_info: PgContainerInfo, dorm_seeded: DormSeededEnv, tmp_path: Path
) -> None:
    dsn, pool_mode = worker_db_dsn(pg_info, dorm_seeded.schema), pg_info.pool_mode.value
    tmpl = (
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "async def test_{name}() -> None:\n"
        "    pool = await pgd.Pool.connect(\n"
        "        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pm!r})\n"
        "    )\n"
        "    q = pgd.select(Guest).where(pgd.func('uuidv7').is_not_null()){suffix}\n"
        "    try: await pool.all(q)\n"
        "    finally: await pool.close()\n"
    )
    t_ack, t_unack = tmp_path / "test_ack_worker.py", tmp_path / "test_unack_worker.py"
    t_ack.write_text(
        tmpl.format(
            name="acknowledged_volatile",
            dsn=dsn,
            pm=pool_mode,
            suffix=".allow_unprobeable(reason='worker a ack')",
        ),
        encoding="utf-8",
    )
    t_unack.write_text(
        tmpl.format(name="unacknowledged_volatile", dsn=dsn, pm=pool_mode, suffix=""),
        encoding="utf-8",
    )
    res = _run_pytest_subproc(
        tmp_path, (t_ack, t_unack), ["-n", "2", "--pgdorm-sql-cov-fail-on-unprobeable"]
    )
    assert res.returncode != 0
    assert "--pgdorm-sql-cov-fail-on-unprobeable" in res.stdout
    assert "SKIP (UNACKNOWLEDGED)" in res.stdout


async def test_shortcut_dml_and_sti_rollup_live(dorm_db: TestDB) -> None:
    dorm = await dorm_db.insert(_dorm("D-ROLL"))
    room = await dorm_db.insert(_room(dorm.dormitory_id, "R-101"))
    g = await dorm_db.insert(
        _guest("rollup-guest@savanna.org", first_name="Ada", last_name="Rollup", peanut_points=10)
    )
    note = await dorm_db.insert(
        FrontDeskNote(dormitory_id=dorm.dormitory_id, message="Initial note")
    )
    await dorm_db.insert(CleaningTask(room_id=room.room_id, summary="Sweep floor", done=False))
    await dorm_db.insert(MaintenanceTask(room_id=room.room_id, summary="Fix tap", done=False))

    with sql_coverage() as cov:
        await dorm_db.update(g.guest_id, pgd.Patch(Guest, peanut_points=99), tag="sc.upd")
        with pytest.raises(pgd.errors.NoResultError):
            await dorm_db.update(-999, pgd.Patch(Guest, peanut_points=100), tag="sc.upd")
        fresh = await dorm_db.update(note, pgd.Patch(FrontDeskNote, message="Updated"))
        with pytest.raises(pgd.errors.OptimisticLockError):
            await dorm_db.update(note, pgd.Patch(FrontDeskNote, message="Stale"))
        assert fresh.message == "Updated"
        with pytest.raises(pgd.errors.OptimisticLockError):
            await dorm_db.delete(note)
        assert await dorm_db.delete(fresh) is True
        await dorm_db.all(
            pgd.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.q1")
        )
        await dorm_db.all(
            pgd.select(CleaningTask).where(CleaningTask.summary == "Sweep floor").tag("sti.q2")
        )

    report = cov.report()
    by_tag = {q.op_tag: q for q in report.queries}
    assert report.probe_error_queries == ()
    assert {b.kind for b in by_tag["sc.upd"].branches} == {SqlBranchKind.DML_MATCH}
    assert by_tag["sc.upd"].covered_count == by_tag["sc.upd"].total_count == 2
    opt_qs = [
        q
        for q in report.queries
        if any(b.kind is SqlBranchKind.OPTIMISTIC_LOCK for b in q.branches)
    ]
    assert len(opt_qs) == 2
    assert all(q.covered_count == q.total_count == 2 for q in opt_qs)

    rollup_q = by_tag["table_filter:ops.task:sti_discriminator"]
    assert (rollup_q.covered_count, rollup_q.total_count, rollup_q.executions) == (2, 2, 2)
    assert rollup_q.callsites
    assert rollup_q.callsites[0].is_definition is True
    for tag in ("sti.q1", "sti.q2"):
        assert len(by_tag[tag].branches) == 4
        assert all(
            "task_kind_type_id" not in b.sql_fragment
            for b in by_tag[tag].branches
            if b.kind is SqlBranchKind.WHERE_PREDICATE
        )


async def test_dynamic_pg_proc_safe_functions_silent_and_fail_closed(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    import pgdorm.migrate as pgdm
    from tests.test_support.factories import create_dorm_schema
    from tests.test_support.onboarding import load_sql_schema

    await create_dorm_schema(pg_db)
    await pgdm.apply_ddl(pg_db, pgdm.CreateExtension(name="pg_trgm", schema="public"))
    load_sql_schema(
        pg_db,
        pg_info,
        "CREATE OR REPLACE FUNCTION double_points(n bigint) "
        "RETURNS bigint LANGUAGE sql IMMUTABLE AS $$ SELECT n * 2 $$;"
        "CREATE OR REPLACE FUNCTION mixed_vol(n bigint) "
        "RETURNS bigint LANGUAGE sql IMMUTABLE AS $$ SELECT n $$;"
        "CREATE OR REPLACE FUNCTION mixed_vol(s text) "
        "RETURNS text LANGUAGE sql VOLATILE AS $$ SELECT s || clock_timestamp()::text $$;",
    )
    await pg_db.insert(
        _guest("trgm-1@savanna.org", first_name="Jumbo", last_name="Tusk", peanut_points=30)
    )
    await pg_db.insert(
        _guest("trgm-2@savanna.org", first_name="Zebra", last_name="Stripe", peanut_points=5)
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

    b0 = pg_db.stats()
    assert len(await pg_db.all(trgm_q)) == 1
    b1 = pg_db.stats()
    with sql_coverage() as cov:
        s0 = pg_db.stats()
        async with pg_db.trace() as tr:
            assert len(await pg_db.all(trgm_q)) == 1
        s1 = pg_db.stats()
        assert tr.rtts == 1
        assert (s1.rtts_total - s0.rtts_total) == (b1.rtts_total - b0.rtts_total) == 1
        assert (s1.queries_executed - s0.queries_executed) == (
            b1.queries_executed - b0.queries_executed
        )
        async with pg_db.pipeline() as pipe:
            h_udf, h_mixed = pipe.add(udf_q), pipe.add(mixed_q)
        assert (len(h_udf.all()), len(h_mixed.all())) == (1, 2)
        assert len([row async for batch in pg_db.stream(trgm_q) for row in batch]) == 1
        await pg_db.stream(trgm_q).aclose()

    report = cov.report()
    by_tag = {q.op_tag: q for q in report.queries}
    assert report.probe_error_queries == ()
    assert by_tag["dyn.trgm"].is_probeable is True
    assert by_tag["dyn.trgm"].covered_count >= 2
    assert by_tag["dyn.udf"].is_probeable is True
    assert by_tag["dyn.udf"].covered_count >= 2
    assert (by_tag["dyn.mixed"].is_probeable, by_tag["dyn.mixed"].unprobeable_reason) == (
        False,
        "volatile_function:mixed_vol",
    )
