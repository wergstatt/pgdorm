"""Live PostgreSQL 19 pytest-xdist merging, pytest-cov co-execution, and ContextVar concurrency."""

import asyncio
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Protocol, cast

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    SqlCoverageRecorder,
    SqlCoverageReport,
    TestDB,
    sql_coverage,
)
from tests.test_support.dorm import Dormitory, Guest, Room, Species
from tests.test_support.factories import DormSeededEnv
from tests.test_support.fixtures import worker_db_dsn


class _CovStateProto(Protocol):
    session: SqlCoverageRecorder | None


class _SqlCovModProto(Protocol):
    _STATE: _CovStateProto


def _current_session_recorder() -> SqlCoverageRecorder | None:
    mod = cast(_SqlCovModProto, importlib.import_module("pgdorm.runtime._sql_cov._sql_cov"))
    return mod._STATE.session


@pytest.mark.pool_mode("direct")
async def test_live_over_64_branch_dormitory_case_and_xdist_merge(
    pg_info: PgContainerInfo,
    dorm_db: TestDB,
    tmp_path: Path,
) -> None:
    # Seed guests hitting arm 0, arm 64, arm 70, and arm 75 (ELSE) of a 75-arm CASE WHEN.
    guests = [
        Guest(
            email=f"tier-{pts}@savanna.org",
            first_name="Arm",
            last_name=f"P{pts}",
            species_type_id=Species.SAVANNA,
            country="KE",
            peanut_points=pts,
        )
        for pts in (0, 64, 70, 999)
    ]
    await dorm_db.insert_many(guests)

    arms = [(Guest.peanut_points == i, pgd.lit(f"tier_{i}")) for i in range(75)]
    stmt = (
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.case(*arms, else_=pgd.lit("other")))
        .order_by(Guest.guest_id.asc())
    )

    with sql_coverage() as cov:
        rows = await dorm_db.all(stmt)
    assert len(rows) == 4

    report = cov.report()
    assert report.probe_error_queries == ()
    assert len(report.queries) == 1
    q = report.queries[0]
    expected_mask = (1 << 0) | (1 << 64) | (1 << 70) | (1 << 75)
    assert q.total_count == 76
    assert q.hit_mask == expected_mask
    assert q.hit_mask >= (1 << 65)
    assert q.covered_count == 4

    # Round-trip >64-bit live report through payload, JSON, and merge.
    assert SqlCoverageReport.from_payload(report.to_payload()).queries[0].hit_mask == expected_mask
    assert SqlCoverageReport.from_json(report.to_json()).queries[0].hit_mask == expected_mask
    assert report.merge(report).queries[0].hit_mask == expected_mask

    assert dorm_db.schema is not None
    # Spawn real `pytest -n 2` where worker A hits arm 0 and worker B hits arms 70 & 75 (ELSE).
    dsn = worker_db_dsn(pg_info, dorm_db.schema)
    pool_mode = pg_info.pool_mode.value
    out_json = tmp_path / "xdist-76-branches.json"

    worker_template = """
import pgdorm as pgd
from tests.test_support.dorm import Guest

async def test_case_arm_{label}() -> None:
    pool = await pgd.Pool.connect(
        {dsn!r},
        max_size=2,
        pool_mode=pgd.enums.PoolMode({pool_mode!r}),
    )
    try:
        arms = [(Guest.peanut_points == i, pgd.lit(f"tier_{{i}}")) for i in range(75)]
        stmt = (
            pgd.select(Guest)
            .columns(Guest.guest_id, pgd.case(*arms, else_=pgd.lit("other")))
            .where(Guest.peanut_points.in_any({points!r}))
        )
        rows = await pool.all(stmt)
        assert len(rows) == {expected_rows}
    finally:
        await pool.close()
"""
    test_a = tmp_path / "test_arms_low.py"
    test_b = tmp_path / "test_arms_high.py"
    test_a.write_text(
        worker_template.format(
            label="low", dsn=dsn, pool_mode=pool_mode, points=[0], expected_rows=1
        ),
        encoding="utf-8",
    )
    test_b.write_text(
        worker_template.format(
            label="high", dsn=dsn, pool_mode=pool_mode, points=[70, 999], expected_rows=2
        ),
        encoding="utf-8",
    )

    proc = await asyncio.to_thread(
        subprocess.run,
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
            "--pgdorm-sql-cov-fail-under=0",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            str(test_a),
            str(test_b),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    merged = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert len(merged.queries) == 1
    mq = merged.queries[0]
    assert mq.total_count >= 76
    # Verify high CASE WHEN bits (>64) survived xdist worker serialization and controller merge.
    covered_outcomes = {b.outcome for b in mq.covered_branches}
    assert {"when[0]", "when[70]", "else"} <= covered_outcomes
    assert mq.hit_mask >= (1 << 65)


async def test_live_concurrent_asyncio_gather_scoped_and_session_recorders(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    prior_session = _current_session_recorder()
    session_rec = SqlCoverageRecorder()
    session_rec.install_session()

    async def _run_even() -> SqlCoverageReport:
        with sql_coverage() as cov:
            rows = await ro.all(
                pgd.select(Guest).where(Guest.peanut_points >= -1).tag("guest.points")
            )
            assert rows
            await ro.all(
                pgd.select(Dormitory).where(Dormitory.code == "MISSING-CODE").tag("dorm.code")
            )
        return cov.report()

    async def _run_odd() -> SqlCoverageReport:
        with sql_coverage() as cov:
            rows = await ro.all(
                pgd.select(Guest).where(Guest.peanut_points >= 1_000_000).tag("guest.points")
            )
            assert rows == []
            await ro.all(pgd.select(Room).where(Room.max_guests > 0).tag("room.capacity"))
        return cov.report()

    try:
        reports = await asyncio.gather(
            _run_even(),
            _run_odd(),
            _run_even(),
            _run_odd(),
            _run_even(),
            _run_odd(),
        )
        session_report = session_rec.report()
    finally:
        session_rec.uninstall_session()
        if prior_session is not None:
            prior_session.install_session()

    # Verify zero cross-talk between sibling asyncio tasks.
    for idx, rep in enumerate(reports):
        assert rep.probe_error_queries == ()
        by_tag = {q.op_tag: q for q in rep.queries}
        assert len(rep.queries) == 2
        guest_q = by_tag["guest.points"]
        assert guest_q.executions == 1
        assert guest_q.covered_count == 1
        if idx % 2 == 0:
            assert set(by_tag) == {"guest.points", "dorm.code"}
            assert [b.outcome for b in guest_q.covered_branches] == ["true"]
        else:
            assert set(by_tag) == {"guest.points", "room.capacity"}
            assert [b.outcome for b in guest_q.covered_branches] == ["false"]

    # Verify session recorder aggregated all 6 concurrent tasks completely.
    assert session_report.probe_error_queries == ()
    sess_by_tag = {q.op_tag: q for q in session_report.queries}
    assert set(sess_by_tag) == {"guest.points", "dorm.code", "room.capacity"}
    sess_guest = sess_by_tag["guest.points"]
    assert sess_guest.executions == 6
    assert sess_guest.covered_count == 2
    assert sess_guest.coverage_pct == 100.0
    assert sess_by_tag["dorm.code"].executions == 3
    assert sess_by_tag["room.capacity"].executions == 3


@pytest.mark.pool_mode("direct")
def test_live_cross_module_prepared_callable_and_pytest_cov_xdist(
    pg_info: PgContainerInfo,
    dorm_seeded: DormSeededEnv,
    tmp_path: Path,
) -> None:
    app_pkg = tmp_path / "dorm_app_callable"
    app_pkg.mkdir()
    (app_pkg / "__init__.py").write_text("", encoding="utf-8")
    queries_py = app_pkg / "queries.py"
    queries_py.write_text(
        "import pgdorm as pgd\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_BY_EMAIL = pgd.prepare(\n"
        "    lambda email: pgd.select(Guest).where(Guest.email == email)\n"
        ")\n",
        encoding="utf-8",
    )

    dsn = worker_db_dsn(pg_info, dorm_seeded.schema)
    pool_mode = pg_info.pool_mode.value
    existing_email = dorm_seeded.seed.guests[0].email
    out_json = tmp_path / "app-callable-cov.json"

    test_template = """
import pgdorm as pgd
from dorm_app_callable.queries import FIND_BY_EMAIL

async def test_exec_{side}() -> None:
    pool = await pgd.Pool.connect(
        {dsn!r},
        max_size=2,
        pool_mode=pgd.enums.PoolMode({pool_mode!r}),
    )
    try:
        rows = await pool.all(FIND_BY_EMAIL.bind({email!r}))
        assert len(rows) == {expected}
    finally:
        await pool.close()
"""
    t_true = tmp_path / "test_b_true.py"
    t_false = tmp_path / "test_b_false.py"
    t_true.write_text(
        test_template.format(
            side="true", dsn=dsn, pool_mode=pool_mode, email=existing_email, expected=1
        ),
        encoding="utf-8",
    )
    t_false.write_text(
        test_template.format(
            side="false", dsn=dsn, pool_mode=pool_mode, email="missing@savanna.invalid", expected=0
        ),
        encoding="utf-8",
    )

    proc = subprocess.run(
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
            f"pythonpath={tmp_path} {Path.cwd()} {Path.cwd() / 'examples'}",
            "--cov=dorm_app_callable",
            "--cov-branch",
            "--cov-fail-under=100",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-source=dorm_app_callable",
            "--pgdorm-sql-cov-fail-under=100",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            str(t_true),
            str(t_false),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
    combined = proc.stdout + "\n" + proc.stderr
    assert proc.returncode == 0, combined
    assert "module-not-measured" not in combined
    assert "already-imported" not in combined

    merged = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert merged.total_branches == 2
    assert merged.coverage_pct == 100.0
    assert all(
        Path(cs.file).resolve() == queries_py.resolve()
        for q in merged.queries
        for cs in q.callsites
    )


@pytest.mark.pool_mode("direct")
def test_live_cross_module_prepared_statement_attribution(
    pg_info: PgContainerInfo,
    dorm_seeded: DormSeededEnv,
    tmp_path: Path,
) -> None:
    app_pkg = tmp_path / "dorm_app_stmt"
    app_pkg.mkdir()
    (app_pkg / "__init__.py").write_text("", encoding="utf-8")
    (app_pkg / "queries.py").write_text(
        "import pgdorm as pgd\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_BY_EMAIL_STMT = pgd.prepare(\n"
        "    pgd.select(Guest).where(Guest.email == pgd.param('email', str))\n"
        ")\n",
        encoding="utf-8",
    )

    dsn = worker_db_dsn(pg_info, dorm_seeded.schema)
    pool_mode = pg_info.pool_mode.value
    existing_email = dorm_seeded.seed.guests[0].email
    test_b = tmp_path / "test_exec_stmt.py"
    test_b.write_text(
        f"import pgdorm as pgd\n"
        f"from dorm_app_stmt.queries import FIND_BY_EMAIL_STMT\n"
        f"async def test_both_arms() -> None:\n"
        f"    pool = await pgd.Pool.connect({dsn!r}, max_size=2, "
        f"pool_mode=pgd.enums.PoolMode({pool_mode!r}))\n"
        f"    try:\n"
        f"        hit = await pool.all(FIND_BY_EMAIL_STMT.bind(email={existing_email!r}))\n"
        f"        miss = await pool.all(FIND_BY_EMAIL_STMT.bind(email='missing@savanna.invalid'))\n"
        f"        assert len(hit) == 1 and miss == []\n"
        f"    finally:\n"
        f"        await pool.close()\n",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-header",
            "-o",
            "addopts=-q",
            "-o",
            "asyncio_mode=auto",
            "-o",
            f"pythonpath={tmp_path} {Path.cwd()} {Path.cwd() / 'examples'}",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-source=dorm_app_stmt",
            "--pgdorm-sql-cov-fail-under=100",
            str(test_b),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
    assert proc.returncode == 0, proc.stdout


@pytest.mark.pool_mode("direct")
def test_live_all_unprobeable_run_fail_under_zero_vs_positive(
    pg_info: PgContainerInfo,
    dorm_seeded: DormSeededEnv,
    tmp_path: Path,
) -> None:
    dsn = worker_db_dsn(pg_info, dorm_seeded.schema)
    pool_mode = pg_info.pool_mode.value
    out_json = tmp_path / "unprobeable-live.json"
    test_f = tmp_path / "test_volatile_only.py"
    test_f.write_text(
        f"import pgdorm as pgd\n"
        f"from tests.test_support.dorm import Guest\n"
        f"async def test_volatile_select() -> None:\n"
        f"    pool = await pgd.Pool.connect({dsn!r}, max_size=2, "
        f"pool_mode=pgd.enums.PoolMode({pool_mode!r}))\n"
        f"    try:\n"
        f"        rows = await pool.all(pgd.select(Guest).where(pgd.func('random') >= 0.0))\n"
        f"        assert rows\n"
        f"    finally:\n"
        f"        await pool.close()\n",
        encoding="utf-8",
    )

    base_cmd = [
        sys.executable,
        "-m",
        "pytest",
        "--no-header",
        "-o",
        "addopts=-q",
        "-o",
        "asyncio_mode=auto",
        "-o",
        f"pythonpath={Path.cwd()} {Path.cwd() / 'examples'}",
        "--pgdorm-sql-cov",
    ]
    res_zero = subprocess.run(
        [
            *base_cmd,
            "--pgdorm-sql-cov-fail-under=0",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            str(test_f),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
    assert res_zero.returncode == 0, res_zero.stdout
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["summary"]["total_branches"] == 0
    assert data["summary"]["unprobeable_queries"] == 1

    res_pos = subprocess.run(
        [*base_cmd, "--pgdorm-sql-cov-fail-under=1", str(test_f)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COVERAGE_FILE": str(tmp_path / ".coverage")},
    )
    assert res_pos.returncode != 0
    assert "0 coverable SQL branches" in res_pos.stdout
