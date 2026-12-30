"""Live PostgreSQL 19 + PgBouncer integration tests for structural SQL AST branch coverage."""

import importlib
import json
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    SqlBranchKind,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    SqlCoverageReport,
    TestDB,
    sql_coverage,
)
from pgdorm.typing import Connection
from tests.integration.testing._branch_helpers import (
    _guest,
    _run_pytest_subproc,
)
from tests.test_support.dorm import Dormitory, Guest, Room, Species
from tests.test_support.factories import DormSeededEnv
from tests.test_support.fixtures import worker_db_dsn


async def test_sql_coverage_live_where_case_join_and_trace_invisibility(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    stmt = (
        pgd.select(Guest)
        .columns(
            Guest.guest_id,
            pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("regular")),
            pgd.fn.coalesce(Guest.phone, pgd.lit("none")),
        )
        .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
        .order_by(Guest.guest_id.asc())
    )
    async with ro.trace() as tr_baseline:
        await ro.all(stmt)
    with sql_coverage() as cov:
        async with ro.trace() as tr:
            rows = await ro.all(stmt)
        assert tr.rtts == tr_baseline.rtts == 1
        assert tr.statement_count == tr_baseline.statement_count
        assert rows
        await ro.all(
            pgd.select(Dormitory)
            .left_join(Room)
            .columns(Dormitory.code, Room.number)
            .order_by(Dormitory.dormitory_id.asc())
        )

    report = cov.report()
    assert report.total_branches > 0
    assert report.covered_branches > 0
    assert report.probe_error_queries == ()
    rt = SqlCoverageReport.from_json(report.to_json())
    assert (rt.total_branches, rt.covered_branches) == (
        report.total_branches,
        report.covered_branches,
    )


async def test_sql_cov_fixture_live_and_read_pool(
    dorm_seeded: DormSeededEnv, sql_cov: SqlCoverageRecorder
) -> None:
    ro = dorm_seeded.pool
    async with ro.trace() as tr:
        found = await ro.one_or_none(
            pgd.select(Guest).where(Guest.email == dorm_seeded.seed.guests[0].email)
        )
    assert found is not None
    assert tr.rtts == 1
    assert (
        await ro.one_or_none(pgd.select(Guest).where(Guest.email == "nobody@example.invalid"))
        is None
    )
    report = sql_cov.report()
    assert report.total_branches >= 2
    assert report.covered_branches == report.total_branches
    assert report.probe_error_queries == ()
    report.assert_min_coverage(100.0)


async def test_sql_coverage_live_dml_on_conflict_and_pipeline_trace(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest)
        .values(_guest("cov-jumbo@savanna.org", last_name="Kalahari", peanut_points=10))
        .returning(Guest)
    )
    with sql_coverage() as cov:
        async with (
            dorm_db.trace() as tr,
            dorm_db.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h_hit = pipe.add(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 5)
                .where(Guest.email == "cov-jumbo@savanna.org")
                .returning(Guest.guest_id)
            )
            h_zero = pipe.add(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 5)
                .where(Guest.email == "nonexistent@savanna.org")
                .returning(Guest.guest_id)
            )
        assert tr.rtts == 1
        assert len(h_hit.all()) == 1
        assert h_zero.all() == []
        await dorm_db.all(
            pgd.insert(Guest)
            .values(
                [
                    _guest("cov-jumbo@savanna.org", last_name="Kalahari", peanut_points=25),
                    _guest(
                        "cov-pip@borneo.org",
                        first_name="Pip",
                        last_name="Kinabatangan",
                        species=Species.PYGMY,
                        country="MY",
                        peanut_points=40,
                    ),
                ],
            )
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest.email)
        )
    report = cov.report()
    assert report.probe_error_queries == ()
    kinds = {b.kind for q in report.queries for b in q.covered_branches}
    assert {SqlBranchKind.DML_MATCH, SqlBranchKind.ON_CONFLICT_OUTCOME} <= kinds
    report.assert_min_coverage(100.0)


async def test_sql_coverage_live_sources_filter(dorm_db: TestDB) -> None:
    with sql_coverage(SqlCoverageConfig(sources=("pgdorm",))) as cov:
        await dorm_db.all(pgd.select(Guest).where(Guest.email == "missing@savanna.org"))
        await pgd.doctor(dorm_db)
    report = cov.report()
    assert report.probe_error_queries == ()
    assert all("tests/" not in cs.file.as_posix() for q in report.queries for cs in q.callsites)


@pytest.mark.pool_mode("direct")
def test_sql_coverage_pytest_xdist_cli_live(
    pg_info: PgContainerInfo, dorm_seeded: DormSeededEnv, tmp_path: Path
) -> None:
    out = {
        k: tmp_path / f"xdist-sql-cov.{ext}"
        for k, ext in (
            ("json", "json"),
            ("lcov", "lcov"),
            ("cobertura", "xml"),
            ("codequality", "cq.json"),
        )
    }
    dsn, pool_mode, email = (
        worker_db_dsn(pg_info, dorm_seeded.schema),
        pg_info.pool_mode.value,
        dorm_seeded.seed.guests[0].email,
    )
    tmpl = (
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "async def test_branch_{side}() -> None:\n"
        "    pool = await pgd.Pool.connect(\n"
        "        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pm!r})\n"
        "    )\n"
        "    try:\n"
        "        rows = await pool.all(pgd.select(Guest).where(Guest.email == {email!r}))\n"
        "        assert len(rows) == {exp}\n"
        "    finally: await pool.close()\n"
    )
    ta, tb = tmp_path / "test_worker_a.py", tmp_path / "test_worker_b.py"
    ta.write_text(
        tmpl.format(side="true", dsn=dsn, pm=pool_mode, email=email, exp=1), encoding="utf-8"
    )
    tb.write_text(
        tmpl.format(side="false", dsn=dsn, pm=pool_mode, email="missing@savanna.org", exp=0),
        encoding="utf-8",
    )
    res = _run_pytest_subproc(
        tmp_path,
        (ta, tb),
        [
            "-n",
            "2",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=100",
            f"--pgdorm-sql-cov-base-dir={tmp_path}",
            "--pgdorm-sql-cov-fail-on-probe-error",
            *(f"--pgdorm-sql-cov-report={k}:{p}" for k, p in out.items()),
        ],
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert all(p.is_file() for p in out.values())
    assert "BRDA:" in out["lcov"].read_text(encoding="utf-8")
    assert "coverage-04.dtd" in out["cobertura"].read_text(encoding="utf-8")
    assert json.loads(out["codequality"].read_text(encoding="utf-8")) == []
    merged = SqlCoverageReport.from_payload(json.loads(out["json"].read_text(encoding="utf-8")))
    assert merged.total_branches >= 2
    assert merged.coverage_pct == 100.0


async def test_sql_coverage_live_order_independence_and_exporters(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    q_hit = pgd.select(Guest).where(Guest.email == dorm_seeded.seed.guests[0].email)
    q_miss = pgd.select(Guest).where(Guest.email == "nobody@example.invalid")
    with sql_coverage() as cov_ab:
        await ro.one_or_none(q_hit)
        await ro.one_or_none(q_miss)
    with sql_coverage() as cov_ba:
        await ro.one_or_none(q_miss)
        await ro.one_or_none(q_hit)
    ab, ba = cov_ab.report(), cov_ba.report()
    assert ab.covered_branches == ba.covered_branches == ab.total_branches
    assert [q.hit_mask for q in ab.queries] == [q.hit_mask for q in ba.queries]
    assert "BRF:" in ab.to_lcov()
    assert "coverage-04.dtd" in ab.to_cobertura()
    assert json.loads(ab.to_codequality()) == []


@pytest.mark.pool_mode("direct")
async def test_sql_coverage_inactive_fast_path_and_connection_execute(
    dorm_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    assert dorm_db.schema is not None
    dsn = worker_db_dsn(pg_info, dorm_db.schema)

    async def _after_connect(conn: Connection) -> None:
        await conn.all(pgd.select(Guest).where(Guest.guest_id == -1))
        await conn.execute(
            pgd.update(Guest).set(peanut_points=Guest.peanut_points).where(Guest.guest_id == -1)
        )

    with sql_coverage():
        p_active = await pgd.Pool.connect(
            dsn,
            max_size=1,
            pool_mode=pg_info.pool_mode,
            config=pgd.PoolConfig(after_connect=_after_connect),
        )
        try:
            await p_active.all(pgd.select(Guest).where(Guest.guest_id == -1))
        finally:
            await p_active.close()

    plugin_mod = importlib.import_module("pgdorm.testing._pytest_plugin")
    state = request.config.stash.get(plugin_mod._STATE_KEY, None)
    if state is not None:
        state.recorder.uninstall_session()
    try:
        q = pgd.select(Guest).where(Guest.guest_id == -1)
        await dorm_db.all(q)
        await dorm_db.get(Guest, -1)
        await dorm_db.json(q)
        async for _ in dorm_db.stream(q):
            pass
        await dorm_db.execute(
            pgd.update(Guest).set(peanut_points=Guest.peanut_points).where(Guest.guest_id == -1)
        )
        async with dorm_db.pipeline() as pipe:
            pipe.add(q)
        p_inactive = await pgd.Pool.connect(
            dsn,
            max_size=1,
            pool_mode=pg_info.pool_mode,
            config=pgd.PoolConfig(after_connect=_after_connect),
        )
        try:
            await p_inactive.all(q)
        finally:
            await p_inactive.close()
    finally:
        if state is not None:
            state.recorder.install_session()


async def test_sql_coverage_live_allow_unprobeable_and_stale_ack(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pgd.insert(Guest)
        .values(
            _guest(
                "ack-probe@savanna.org", first_name="Ack", last_name="Elephant", peanut_points=30
            )
        )
        .returning(Guest)
    )
    with sql_coverage() as cov:
        await dorm_db.all(
            pgd.select(Guest)
            .where(pgd.func("uuidv7").is_not_null())
            .allow_unprobeable(reason="live uuidv7 probe")
        )
        await dorm_db.all(pgd.select(Guest).where(pgd.func("random") >= 0.0))
        for email in ("ack-probe@savanna.org", "missing-ack@savanna.org"):
            await dorm_db.one_or_none(
                pgd.select(Guest)
                .where(Guest.email == email)
                .allow_unprobeable(reason="stale workaround")
            )
    report = cov.report()
    assert report.probe_error_queries == ()
    assert len(report.acknowledged_unprobeable_queries) == 1
    assert report.acknowledged_unprobeable_queries[0].unprobeable_ack_reason == "live uuidv7 probe"
    assert len(report.unacknowledged_unprobeable_queries) == 1
    assert (
        report.unacknowledged_unprobeable_queries[0].unprobeable_reason
        == "volatile_function:random"
    )
    assert len(report.stale_unprobeable_acks) == 1
    assert report.total_branches >= 2
    assert report.covered_branches == report.total_branches
    term = report.format_term()
    assert all(
        s in term for s in ("SKIP (ack: live uuidv7 probe)", "SKIP (UNACKNOWLEDGED)", "STALE_ACK")
    )
