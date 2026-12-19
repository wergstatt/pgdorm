"""Live PostgreSQL 19 + PgBouncer integration tests for structural SQL AST branch coverage."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SqlBranchKind,
    SqlCoverageRecorder,
    SqlCoverageReport,
    TestDB,
    assert_rls_coverage,
    sql_coverage,
)
from pgdorm.typing import Connection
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


async def test_sql_coverage_live_where_case_join_and_trace_invisibility(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    tier_label = pg.case(
        (Guest.peanut_points >= 50, pg.lit("vip")),
        else_=pg.lit("regular"),
    )
    stmt = (
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            tier_label,
            pg.coalesce(Guest.phone, pg.lit("none")),
        )
        .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
        .order_by(Guest.guest_id.asc())
    )

    # Coverage probes must be 100% invisible to `pool.trace()` RTT and statement counts.
    async with ro.trace() as tr_baseline:
        await ro.all(stmt)
    with sql_coverage() as cov:
        async with ro.trace() as tr:
            rows = await ro.all(stmt)
        assert tr.rtts == tr_baseline.rtts == 1
        assert tr.statement_count == tr_baseline.statement_count
        assert rows

        # Outer LEFT JOIN probe (matched + unmatched rooms/dormitories).
        left_join_q = (
            pg.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.code, Room.number)
            .order_by(Dormitory.dormitory_id.asc())
        )
        await ro.all(left_join_q)

    report = cov.report()
    assert report.total_branches > 0
    assert report.covered_branches > 0
    assert report.probe_error_queries == ()

    # JSON serialization round-trip preserves exact branch counts and hit masks.
    raw_json = report.to_json()
    roundtripped = SqlCoverageReport.from_json(raw_json)
    assert roundtripped.total_branches == report.total_branches
    assert roundtripped.covered_branches == report.covered_branches


async def test_sql_cov_fixture_live_and_read_pool(
    dorm_seeded: DormSeededEnv,
    sql_cov: SqlCoverageRecorder,
) -> None:
    ro = dorm_seeded.pool
    existing_email = dorm_seeded.seed.guests[0].email
    q_match = pg.select(Guest).where(Guest.email == existing_email)
    q_miss = pg.select(Guest).where(Guest.email == "nobody@example.invalid")

    async with ro.trace() as tr:
        found = await ro.one_or_none(q_match)
    assert found is not None
    assert tr.rtts == 1

    missing = await ro.one_or_none(q_miss)
    assert missing is None

    report = sql_cov.report()
    assert report.total_branches >= 2
    assert report.covered_branches == report.total_branches
    assert report.probe_error_queries == ()
    report.assert_min_coverage(100.0)


async def test_sql_coverage_live_dml_on_conflict_and_pipeline_trace(
    dorm_db: TestDB,
) -> None:
    seed_guest = Guest(
        email="cov-jumbo@savanna.org",
        first_name="Jumbo",
        last_name="Kalahari",
        species_type_id=Species.SAVANNA,
        country="KE",
        peanut_points=10,
    )
    await dorm_db.one(pg.insert(Guest).values(seed_guest).returning(Guest))

    with sql_coverage() as cov:
        async with (
            dorm_db.trace() as tr,
            dorm_db.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h_hit = pipe.add(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 5)
                .where(Guest.email == "cov-jumbo@savanna.org")
                .returning(Guest.guest_id)
            )
            h_zero = pipe.add(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 5)
                .where(Guest.email == "nonexistent@savanna.org")
                .returning(Guest.guest_id)
            )
        assert tr.rtts == 1
        assert len(h_hit.all()) == 1
        assert h_zero.all() == []

        # Exercise both ON CONFLICT inserted + conflicted outcomes.
        upsert_rows = [
            Guest(
                email="cov-jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="KE",
                peanut_points=25,
            ),
            Guest(
                email="cov-pip@borneo.org",
                first_name="Pip",
                last_name="Kinabatangan",
                species_type_id=Species.PYGMY,
                country="MY",
                peanut_points=40,
            ),
        ]
        await dorm_db.all(
            pg.insert_many(Guest, upsert_rows)
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest.email)
        )

    report = cov.report()
    assert report.probe_error_queries == ()
    covered_kinds = {b.kind for q in report.queries for b in q.covered_branches}
    assert SqlBranchKind.DML_MATCH in covered_kinds
    assert SqlBranchKind.ON_CONFLICT_OUTCOME in covered_kinds
    report.assert_min_coverage(100.0)


async def test_sql_coverage_live_sources_filter(dorm_db: TestDB) -> None:
    # `sources=("pgdorm",)` excludes test-originated queries and attributes internal ORM queries.
    with sql_coverage(sources=("pgdorm",)) as cov:
        await dorm_db.all(pg.select(Guest).where(Guest.email == "missing@savanna.org"))
        await pg.doctor(dorm_db)

    report = cov.report()
    assert report.probe_error_queries == ()
    for q in report.queries:
        assert all("tests/" not in cs.file for cs in q.callsites)


def test_sql_coverage_pytest_xdist_cli_live(
    pg_info: PgContainerInfo,
    dorm_seeded: DormSeededEnv,
    tmp_path: Path,
) -> None:
    # Spawn a real `pytest -n 2 --pgdorm-sql-cov` run against two test files hitting opposite
    # branches of the same query shape, verifying pytest11 entry-point + xdist merge = 100%.
    test_a = tmp_path / "test_worker_a.py"
    test_b = tmp_path / "test_worker_b.py"
    out_json = tmp_path / "xdist-sql-cov.json"
    out_lcov = tmp_path / "xdist-sql-cov.lcov"
    out_cob = tmp_path / "xdist-sql-cov.xml"
    out_cq = tmp_path / "xdist-sql-cov-cq.json"
    dsn = worker_db_dsn(pg_info, dorm_seeded.schema)
    pool_mode = pg_info.pool_mode.value
    existing_email = dorm_seeded.seed.guests[0].email

    body_template = """
import pgdorm as pg
from pgdorm.typing import Connection
from tests.test_support.dorm import Guest

async def test_branch_{side}() -> None:
    pool = await pg.Pool.connect(
        {dsn!r},
        max_size=2,
        pool_mode=pg.enums.PoolMode({pool_mode!r}),
    )
    try:
        rows = await pool.all(pg.select(Guest).where(Guest.email == {email!r}))
        assert len(rows) == {expected}
    finally:
        await pool.close()
"""
    test_a.write_text(
        body_template.format(
            side="true",
            dsn=dsn,
            pool_mode=pool_mode,
            email=existing_email,
            expected=1,
        ),
        encoding="utf-8",
    )
    test_b.write_text(
        body_template.format(
            side="false",
            dsn=dsn,
            pool_mode=pool_mode,
            email="missing@savanna.org",
            expected=0,
        ),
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
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=100",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            f"--pgdorm-sql-cov-report=lcov:{out_lcov}",
            f"--pgdorm-sql-cov-report=cobertura:{out_cob}",
            f"--pgdorm-sql-cov-report=codequality:{out_cq}",
            f"--pgdorm-sql-cov-base-dir={tmp_path}",
            "--pgdorm-sql-cov-fail-on-probe-error",
            str(test_a),
            str(test_b),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert out_json.is_file()
    assert out_lcov.is_file()
    assert out_cob.is_file()
    assert out_cq.is_file()
    assert "BRDA:" in out_lcov.read_text(encoding="utf-8")
    assert "coverage-04.dtd" in out_cob.read_text(encoding="utf-8")
    assert json.loads(out_cq.read_text(encoding="utf-8")) == []
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    merged = SqlCoverageReport.from_payload(payload)
    assert merged.total_branches >= 2
    assert merged.coverage_pct == 100.0


async def test_sql_coverage_live_order_independence_and_exporters(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    existing_email = dorm_seeded.seed.guests[0].email
    q_hit = pg.select(Guest).where(Guest.email == existing_email)
    q_miss = pg.select(Guest).where(Guest.email == "nobody@example.invalid")

    # Order A -> B vs B -> A must produce identical branch masks and LCOV/Cobertura/CodeQuality.
    with sql_coverage() as cov_ab:
        await ro.one_or_none(q_hit)
        await ro.one_or_none(q_miss)
    with sql_coverage() as cov_ba:
        await ro.one_or_none(q_miss)
        await ro.one_or_none(q_hit)

    rep_ab = cov_ab.report()
    rep_ba = cov_ba.report()
    assert rep_ab.covered_branches == rep_ba.covered_branches == rep_ab.total_branches
    assert [q.hit_mask for q in rep_ab.queries] == [q.hit_mask for q in rep_ba.queries]
    assert "BRF:" in rep_ab.to_lcov()
    assert "coverage-04.dtd" in rep_ab.to_cobertura()
    assert json.loads(rep_ab.to_codequality()) == []


@pytest.mark.pool_mode("direct")
async def test_sql_coverage_inactive_fast_path_and_connection_execute(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    import importlib

    # 1. Exercise Connection.execute under active sql_coverage() via after_connect.
    dsn = worker_db_dsn(pg_info, dorm_db.schema)

    async def _after_connect_exec(conn: Connection) -> None:
        await conn.all(pg.select(Guest).where(Guest.guest_id == -1))
        await conn.execute(
            pg.update(Guest).set(peanut_points=Guest.peanut_points).where(Guest.guest_id == -1)
        )

    with sql_coverage():
        p_active = await pg.Pool.connect(
            dsn,
            max_size=1,
            pool_mode=pg_info.pool_mode,
            config=pg.PoolConfig(after_connect=_after_connect_exec),
        )
        try:
            await p_active.all(pg.select(Guest).where(Guest.guest_id == -1))
        finally:
            await p_active.close()

    # 2. Temporarily pause any session recorder to exercise the zero-overhead inactive fast path.
    plugin_mod = importlib.import_module("pgdorm.testing._pytest_plugin")
    state = request.config.stash.get(plugin_mod._STATE_KEY, None)
    if state is not None:
        state.recorder.uninstall_session()
    try:
        q = pg.select(Guest).where(Guest.guest_id == -1)
        await dorm_db.all(q)
        await dorm_db.get(Guest, -1)
        await dorm_db.json(q)
        async for _ in dorm_db.stream(q):
            pass
        await dorm_db.execute(
            pg.update(Guest).set(peanut_points=Guest.peanut_points).where(Guest.guest_id == -1)
        )
        async with dorm_db.pipeline() as pipe:
            pipe.add(q)
        p_inactive = await pg.Pool.connect(
            dsn,
            max_size=1,
            pool_mode=pg_info.pool_mode,
            config=pg.PoolConfig(after_connect=_after_connect_exec),
        )
        try:
            await p_inactive.all(q)
        finally:
            await p_inactive.close()
    finally:
        if state is not None:
            state.recorder.install_session()


async def test_sql_coverage_live_allow_unprobeable_and_stale_ack(
    dorm_db: TestDB,
) -> None:
    seed_guest = Guest(
        email="ack-probe@savanna.org",
        first_name="Ack",
        last_name="Elephant",
        species_type_id=Species.SAVANNA,
        country="KE",
        peanut_points=30,
    )
    await dorm_db.one(pg.insert(Guest).values(seed_guest).returning(Guest))

    with sql_coverage() as cov:
        # 1. Acknowledged unprobeable query (uuidv7)
        await dorm_db.one(
            pg.select_expr(pg.func("uuidv7")).allow_unprobeable(reason="live uuidv7 probe")
        )
        # 2. Unacknowledged unprobeable query (random)
        await dorm_db.one(pg.select_expr(pg.func("random")))
        # 3. Probeable query with stale .allow_unprobeable -> STILL probed & counted!
        await dorm_db.one_or_none(
            pg.select(Guest)
            .where(Guest.email == "ack-probe@savanna.org")
            .allow_unprobeable(reason="stale workaround")
        )
        await dorm_db.one_or_none(
            pg.select(Guest)
            .where(Guest.email == "missing-ack@savanna.org")
            .allow_unprobeable(reason="stale workaround")
        )

    report = cov.report()
    assert report.probe_error_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    assert report.acknowledged_unprobeable_queries[0].unprobeable_ack_reason == "live uuidv7 probe"
    assert len(report.unacknowledged_unprobeable_queries) == 1
    assert report.unacknowledged_unprobeable_queries[0].unprobeable_reason == (
        "volatile_function:random"
    )
    assert len(report.stale_unprobeable_acks) == 1
    assert report.total_branches >= 2
    assert report.covered_branches == report.total_branches
    term = report.format_term()
    assert "SKIP (ack: live uuidv7 probe)" in term
    assert "SKIP (UNACKNOWLEDGED)" in term
    assert "STALE_ACK" in term


async def test_sql_coverage_static_vs_live_parity_across_executors(
    dorm_db: TestDB,
) -> None:
    from tests.test_support.dorm import Booking, MudBath

    # Seed a Dormitory Guest for SELECT, PreparedQuery, UPDATE, and aliased UPDATE parity.
    guest = await dorm_db.one(
        pg.insert(Guest)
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
    sel_q = pg.select(Guest).where(Guest.email == guest.email)
    prep_q = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))
    prep_in = pg.prepare(lambda ids: pg.select(Guest).where(Guest.guest_id.in_any(ids)))
    g_alias = Guest.alias("g2")
    upd_alias_q = (
        pg.update(Booking)
        .from_(g_alias)
        .set(reference_code="PARITY")
        .where((Booking.primary_guest_id == g_alias.guest_id) & (g_alias.email == guest.email))
    )
    upd_mud_q = pg.update(MudBath).set(mud_temp_c=40).where(MudBath.bath_id == -1)
    unp_q = pg.select_expr(pg.func("uuidv7")).allow_unprobeable(reason="parity ack")

    static_sel = pg.inspect_coverage(sel_q)
    static_prep_unbound = pg.inspect_coverage(prep_q)
    static_prep_bound = pg.inspect_coverage(prep_q.bind(email=guest.email))
    static_in_unbound = pg.inspect_coverage(prep_in)
    static_in_bound = pg.inspect_coverage(prep_in.bind(ids=[guest.guest_id]))
    static_upd_alias = pg.inspect_coverage(upd_alias_q)
    static_upd_mud = pg.inspect_coverage(upd_mud_q)
    static_unp = pg.inspect_coverage(unp_q)

    assert static_prep_unbound.shape_hash == static_prep_bound.shape_hash == static_sel.shape_hash
    assert static_prep_unbound.branches == static_prep_bound.branches == static_sel.branches
    assert static_in_unbound.shape_hash == static_in_bound.shape_hash
    assert static_in_unbound.branches == static_in_bound.branches

    with SqlCoverageRecorder(capture_probe_sql=True) as cov:
        await dorm_db.all(sel_q)
        await dorm_db.one(prep_q.bind(email=guest.email))
        await dorm_db.all(prep_in.bind(ids=[guest.guest_id]))
        await dorm_db.json(sel_q, mode=pg.enums.JsonMode.CLIENT)
        await dorm_db.json(sel_q, mode=pg.enums.JsonMode.SERVER)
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
import pgdorm as pg

async def test_acknowledged_volatile() -> None:
    pool = await pg.Pool.connect({dsn!r}, max_size=2, pool_mode=pg.enums.PoolMode({pool_mode!r}))
    try:
        await pool.one(pg.select_expr(pg.func("uuidv7")).allow_unprobeable(reason="worker a ack"))
    finally:
        await pool.close()
""",
        encoding="utf-8",
    )
    test_unack.write_text(
        f"""
import pgdorm as pg

async def test_unacknowledged_volatile() -> None:
    pool = await pg.Pool.connect({dsn!r}, max_size=2, pool_mode=pg.enums.PoolMode({pool_mode!r}))
    try:
        await pool.one(pg.select_expr(pg.func("uuidv7")))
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
        # 1. Shortcut update(Patch, key): only DML_MATCH branches (no redundant PK WHERE branches).
        await dorm_db.update(pg.Patch(Guest, peanut_points=99), g.guest_id, tag="sc.upd")
        with pytest.raises(pg.NoResultError):
            await dorm_db.update(pg.Patch(Guest, peanut_points=100), -999, tag="sc.upd")

        # 2. update_versioned: emits OPTIMISTIC_LOCK (matched + conflict).
        fresh = await dorm_db.update_versioned(note, pg.Patch(FrontDeskNote, message="Updated"))
        with pytest.raises(pg.OptimisticLockError):
            await dorm_db.update_versioned(note, pg.Patch(FrontDeskNote, message="Stale"))
        assert fresh.message == "Updated"

        # 3. STI CleaningTask rolls discriminator into a single table-scoped rollup entry.
        await dorm_db.all(pg.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.q1"))
        await dorm_db.all(
            pg.select(CleaningTask).where(CleaningTask.summary == "Sweep floor").tag("sti.q2")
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
    assert len(opt_queries) == 1
    assert opt_queries[0].covered_count == opt_queries[0].total_count == 2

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
    import pgdorm.migrate as pgm
    from tests.test_support.factories import create_dorm_schema
    from tests.test_support.onboarding import load_sql_schema

    await create_dorm_schema(pg_db)
    await pgm.apply_ddl(pg_db, pgm.CreateExtension(name="pg_trgm", schema="public"))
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
        pg.select(Guest)
        .where(pg.func("public.similarity", Guest.first_name, "Jumbo") > 0.5)
        .tag("dyn.trgm")
    )
    udf_q = (
        pg.select(Guest).where(pg.func("double_points", Guest.peanut_points) > 20).tag("dyn.udf")
    )
    mixed_q = pg.select(Guest).where(pg.func("mixed_vol", Guest.peanut_points) > 0).tag("dyn.mixed")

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


async def test_schema_side_check_exclude_and_rls_coverage_live(
    dorm_db: TestDB,
    pg_db: TestDB,
) -> None:
    import extensions_and_jsonb as ext_mod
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
        with pytest.raises(pg.CheckViolationError):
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

    # 2. Exclude.where_expr on CabanaHold (checked + exempt + ExclusionViolationError 23P01).
    await pg_db.create_all(ext_mod.EXT_REGISTRY)
    stay = pg.Range(date(2026, 6, 1), date(2026, 6, 5))
    await pg_db.insert(ext_mod.CabanaWindow(cabana_code="CAB-1", during=stay))
    with sql_coverage() as cov_ex:
        await pg_db.insert(ext_mod.CabanaHold(cabana_code="CAB-1", during=stay, confirmed=True))
        await pg_db.insert(ext_mod.CabanaHold(cabana_code="CAB-1", during=stay, confirmed=False))
        with pytest.raises(pg.ExclusionViolationError):
            await pg_db.insert(ext_mod.CabanaHold(cabana_code="CAB-1", during=stay, confirmed=True))
    ex_entries = [
        q for q in cov_ex.report().queries if (q.op_tag or "").startswith("schema_exclude:")
    ]
    assert len(ex_entries) == 1
    assert ex_entries[0].covered_count == ex_entries[0].total_count == 3

    # 3. Policy.with_check_expr live inside ScopedPool + assert_rls_coverage for Policy.using_expr.
    rls_reg = pg.Registry(Workspace, Member, Document, roles=(APP_ROLE,))
    await pg_db.create_all(rls_reg)
    ws1 = await pg_db.insert(Workspace(slug="savanna"))
    ws2 = await pg_db.insert(Workspace(slug="forest"))
    scoped = pg_db.as_role(APP_ROLE, local_settings={CURRENT_TENANT: ws1.workspace_id})

    with sql_coverage() as cov_rls:
        await scoped.insert(Document(workspace_id=ws1.workspace_id, is_public=True, title="OK"))
        with pytest.raises(pg.InsufficientPrivilegeError):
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
            pg_db, Document, role=pg.Role("unknown_role"), policies=("workspace_restrictive",)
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
        gen_rows = await pg_db.all(pg.select(variants_mod.Step2.Room))
        assert len(gen_rows) == 2
        with pytest.raises(pg.PostgresError):
            await pg_db.json(
                pg.select(variants_mod.Step2.Room).where(
                    (variants_mod.Step2.Room.max_weight_kg / pg.lit(0)) > 0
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
        pg.select(Guest)
        .columns(
            pg.greatest(Guest.peanut_points, pg.lit(20)).alias("hi"),
            pg.least(Guest.peanut_points, pg.lit(20)).alias("lo"),
        )
        .tag("strict.gl")
    )
    q_inner = pg.select(Dormitory).join(Room).tag("strict.inner")
    q_lim = pg.select(Guest).order_by(Guest.guest_id.asc()).limit(1).tag("strict.limit")
    q_dist = pg.select(Guest).columns(Guest.country).distinct().tag("strict.distinct")
    q_any = pg.select(Guest).where(Guest.country.in_any(["PT", "KE"])).tag("strict.any")

    with sql_coverage() as cov_default, sql_coverage(strict=True) as cov_strict:
        await dorm_db.all(q_gl)
        await dorm_db.all(q_inner)
        await dorm_db.all(q_lim)
        await dorm_db.all(q_dist)
        await dorm_db.all(q_any)
        await dorm_db.all(pg.select(Guest).where(Guest.country.in_any([])).tag("strict.any"))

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
    q_used = pg.prepare(lambda c: pg.select(Guest).where(Guest.country == c).tag("prep.live.used"))
    q_dead = pg.prepare(
        lambda pts: pg.select(Guest).where(Guest.peanut_points > pts).tag("prep.live.dead")
    )
    with sql_coverage(sources=(_THIS_FILE,), include_unexecuted_prepared=True) as cov:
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
    q = pg.select(Guest).where(Guest.peanut_points > 50).tag("sat.q")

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
    with sql_coverage(exact_counts=True) as cov_exact:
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
    q_prep = pg.prepare(lambda pts: pg.select(Guest).where(Guest.peanut_points > pts).tag("sat.p"))
    q_sti = pg.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sat.sti")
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
    with sql_coverage(exact_counts=True) as cov_sti_exact:
        await dorm_db.all(q_sti)
        await dorm_db.all(q_sti)
    assert any(
        item.op_tag == "table_filter:ops.task:sti_discriminator" and item.executions == 2
        for item in cov_sti_exact.report().queries
    )
