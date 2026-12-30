"""Live PostgreSQL 19 pytest-xdist merging, pytest-cov co-execution, and ContextVar concurrency."""

import asyncio
import importlib
import json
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
from tests.integration.testing._branch_helpers import _guest, _run_pytest_subproc
from tests.test_support.dorm import Dormitory, Guest, Room
from tests.test_support.factories import DormSeededEnv
from tests.test_support.fixtures import worker_db_dsn


class _CovStateProto(Protocol):
    session: SqlCoverageRecorder | None


class _SqlCovModProto(Protocol):
    _STATE: _CovStateProto


def _current_session_recorder() -> SqlCoverageRecorder | None:
    return cast(
        _SqlCovModProto, importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
    )._STATE.session


@pytest.mark.pool_mode("direct")
async def test_live_over_64_branch_dormitory_case_and_xdist_merge(
    pg_info: PgContainerInfo, dorm_db: TestDB, tmp_path: Path
) -> None:
    await dorm_db.insert(
        [
            _guest(
                f"tier-{pts}@savanna.org", first_name="Arm", last_name=f"P{pts}", peanut_points=pts
            )
            for pts in (0, 64, 70, 999)
        ]
    )
    arms = [(Guest.peanut_points == i, pgd.lit(f"tier_{i}")) for i in range(75)]
    stmt = (
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.case(*arms, else_=pgd.lit("other")))
        .order_by(Guest.guest_id.asc())
    )
    with sql_coverage() as cov:
        assert len(await dorm_db.all(stmt)) == 4
    report = cov.report()
    expected_mask = (1 << 0) | (1 << 64) | (1 << 70) | (1 << 75)
    assert report.probe_error_queries == ()
    assert len(report.queries) == 1
    q = report.queries[0]
    assert (q.total_count, q.hit_mask, q.covered_count) == (
        76,
        expected_mask,
        4,
    )
    assert q.hit_mask >= (1 << 65)
    for rt in (
        SqlCoverageReport.from_payload(report.to_payload()),
        SqlCoverageReport.from_json(report.to_json()),
        report.merge(report),
    ):
        assert rt.queries[0].hit_mask == expected_mask

    assert dorm_db.schema is not None
    dsn, pool_mode, out_json = (
        worker_db_dsn(pg_info, dorm_db.schema),
        pg_info.pool_mode.value,
        tmp_path / "xdist-76-branches.json",
    )
    tmpl = (
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "async def test_case_arm_{label}() -> None:\n"
        "    pool = await pgd.Pool.connect(\n"
        "        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pm!r})\n"
        "    )\n"
        "    try:\n"
        "        arms = [(Guest.peanut_points == i, pgd.lit(f'tier_{{i}}')) for i in range(75)]\n"
        "        stmt = pgd.select(Guest).columns(\n"
        "            Guest.guest_id, pgd.case(*arms, else_=pgd.lit('other'))\n"
        "        ).where(Guest.peanut_points.in_any({pts!r}))\n"
        "        assert len(await pool.all(stmt)) == {exp}\n"
        "    finally: await pool.close()\n"
    )
    ta, tb = tmp_path / "test_arms_low.py", tmp_path / "test_arms_high.py"
    ta.write_text(tmpl.format(label="low", dsn=dsn, pm=pool_mode, pts=[0], exp=1), encoding="utf-8")
    tb.write_text(
        tmpl.format(label="high", dsn=dsn, pm=pool_mode, pts=[70, 999], exp=2), encoding="utf-8"
    )
    proc = await asyncio.to_thread(
        _run_pytest_subproc,
        tmp_path,
        (ta, tb),
        [
            "-n",
            "2",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=0",
            f"--pgdorm-sql-cov-report=json:{out_json}",
        ],
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    merged = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert len(merged.queries) == 1
    assert merged.queries[0].total_count >= 76
    assert merged.queries[0].hit_mask >= (1 << 65)
    assert {"when[0]", "when[70]", "else"} <= {
        b.outcome for b in merged.queries[0].covered_branches
    }


async def test_live_concurrent_asyncio_gather_scoped_and_session_recorders(
    dorm_seeded: DormSeededEnv,
) -> None:
    ro = dorm_seeded.pool
    prior_session = _current_session_recorder()
    session_rec = SqlCoverageRecorder()
    session_rec.install_session()

    async def _run(pts: int, expect_rows: bool, second_stmt: object) -> SqlCoverageReport:
        with sql_coverage() as cov:
            rows = await ro.all(
                pgd.select(Guest).where(Guest.peanut_points >= pts).tag("guest.points")
            )
            assert bool(rows) is expect_rows
            await ro.all(second_stmt)  # ty: ignore[invalid-argument-type]
        return cov.report()

    dorm_q = pgd.select(Dormitory).where(Dormitory.code == "MISSING-CODE").tag("dorm.code")
    room_q = pgd.select(Room).where(Room.max_guests > 0).tag("room.capacity")
    try:
        reports = await asyncio.gather(
            *(
                _run(-1, True, dorm_q) if i % 2 == 0 else _run(1_000_000, False, room_q)
                for i in range(6)
            )
        )
        session_report = session_rec.report()
    finally:
        session_rec.uninstall_session()
        if prior_session is not None:
            prior_session.install_session()

    for idx, rep in enumerate(reports):
        by_tag = {q.op_tag: q for q in rep.queries}
        assert rep.probe_error_queries == ()
        assert len(rep.queries) == 2
        gq = by_tag["guest.points"]
        assert (gq.executions, gq.covered_count) == (1, 1)
        assert set(by_tag) == (
            {"guest.points", "dorm.code"} if idx % 2 == 0 else {"guest.points", "room.capacity"}
        )
        assert [b.outcome for b in gq.covered_branches] == (["true"] if idx % 2 == 0 else ["false"])

    sess_by_tag = {q.op_tag: q for q in session_report.queries}
    assert session_report.probe_error_queries == ()
    assert set(sess_by_tag) == {
        "guest.points",
        "dorm.code",
        "room.capacity",
    }
    sg = sess_by_tag["guest.points"]
    assert (sg.executions, sg.covered_count, sg.coverage_pct) == (6, 2, 100.0)
    assert (sess_by_tag["dorm.code"].executions, sess_by_tag["room.capacity"].executions) == (3, 3)


@pytest.mark.pool_mode("direct")
def test_live_cross_module_prepared_callable_and_pytest_cov_xdist(
    pg_info: PgContainerInfo, dorm_seeded: DormSeededEnv, tmp_path: Path
) -> None:
    app_pkg = tmp_path / "dorm_app_callable"
    app_pkg.mkdir()
    (app_pkg / "__init__.py").write_text("", encoding="utf-8")
    queries_py = app_pkg / "queries.py"
    queries_py.write_text(
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "FIND_BY_EMAIL = pgd.prepare(\n"
        "    lambda email: pgd.select(Guest).where(Guest.email == email)\n"
        ")\n",
        encoding="utf-8",
    )
    dsn, pool_mode, email, out_json = (
        worker_db_dsn(pg_info, dorm_seeded.schema),
        pg_info.pool_mode.value,
        dorm_seeded.seed.guests[0].email,
        tmp_path / "app-callable-cov.json",
    )
    tmpl = (
        "import pgdorm as pgd\nfrom dorm_app_callable.queries import FIND_BY_EMAIL\n"
        "async def test_exec_{side}() -> None:\n"
        "    pool = await pgd.Pool.connect(\n"
        "        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pm!r})\n"
        "    )\n"
        "    try: assert len(await pool.all(FIND_BY_EMAIL.bind({email!r}))) == {exp}\n"
        "    finally: await pool.close()\n"
    )
    ta, tb = tmp_path / "test_b_true.py", tmp_path / "test_b_false.py"
    ta.write_text(
        tmpl.format(side="true", dsn=dsn, pm=pool_mode, email=email, exp=1), encoding="utf-8"
    )
    tb.write_text(
        tmpl.format(side="false", dsn=dsn, pm=pool_mode, email="missing@savanna.invalid", exp=0),
        encoding="utf-8",
    )
    proc = _run_pytest_subproc(
        tmp_path,
        (ta, tb),
        [
            "-n",
            "2",
            "--cov=dorm_app_callable",
            "--cov-branch",
            "--cov-fail-under=100",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-source=dorm_app_callable",
            "--pgdorm-sql-cov-fail-under=100",
            f"--pgdorm-sql-cov-report=json:{out_json}",
        ],
        extra_pythonpath=(tmp_path,),
    )
    combined = proc.stdout + "\n" + proc.stderr
    assert proc.returncode == 0, combined
    assert "module-not-measured" not in combined
    assert "already-imported" not in combined
    merged = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert (merged.total_branches, merged.coverage_pct) == (2, 100.0)
    assert all(
        Path(cs.file).resolve() == queries_py.resolve()
        for q in merged.queries
        for cs in q.callsites
    )


@pytest.mark.pool_mode("direct")
def test_live_cross_module_prepared_statement_attribution(
    pg_info: PgContainerInfo, dorm_seeded: DormSeededEnv, tmp_path: Path
) -> None:
    app_pkg = tmp_path / "dorm_app_stmt"
    app_pkg.mkdir()
    (app_pkg / "__init__.py").write_text("", encoding="utf-8")
    (app_pkg / "queries.py").write_text(
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "FIND_BY_EMAIL_STMT = pgd.prepare(\n"
        "    pgd.select(Guest).where(Guest.email == pgd.param('email', str))\n"
        ")\n",
        encoding="utf-8",
    )
    dsn, pool_mode, email = (
        worker_db_dsn(pg_info, dorm_seeded.schema),
        pg_info.pool_mode.value,
        dorm_seeded.seed.guests[0].email,
    )
    tb = tmp_path / "test_exec_stmt.py"
    tb.write_text(
        "import pgdorm as pgd\nfrom dorm_app_stmt.queries import FIND_BY_EMAIL_STMT\n"
        "async def test_both_arms() -> None:\n"
        f"    pool = await pgd.Pool.connect(\n"
        f"        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pool_mode!r})\n"
        f"    )\n"
        "    try:\n"
        f"        assert len(await pool.all(FIND_BY_EMAIL_STMT.bind(email={email!r}))) == 1\n"
        "        assert await pool.all(\n"
        "            FIND_BY_EMAIL_STMT.bind(email='missing@savanna.invalid')\n"
        "        ) == []\n"
        "    finally: await pool.close()\n",
        encoding="utf-8",
    )
    proc = _run_pytest_subproc(
        tmp_path,
        (tb,),
        [
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-source=dorm_app_stmt",
            "--pgdorm-sql-cov-fail-under=100",
        ],
        extra_pythonpath=(tmp_path,),
    )
    assert proc.returncode == 0, proc.stdout


@pytest.mark.pool_mode("direct")
def test_live_all_unprobeable_run_fail_under_zero_vs_positive(
    pg_info: PgContainerInfo, dorm_seeded: DormSeededEnv, tmp_path: Path
) -> None:
    dsn, pool_mode, out_json = (
        worker_db_dsn(pg_info, dorm_seeded.schema),
        pg_info.pool_mode.value,
        tmp_path / "unprobeable-live.json",
    )
    tf = tmp_path / "test_volatile_only.py"
    tf.write_text(
        "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
        "async def test_volatile_select() -> None:\n"
        f"    pool = await pgd.Pool.connect(\n"
        f"        {dsn!r}, max_size=2, pool_mode=pgd.enums.PoolMode({pool_mode!r})\n"
        f"    )\n"
        "    try: assert await pool.all(pgd.select(Guest).where(pgd.func('random') >= 0.0))\n"
        "    finally: await pool.close()\n",
        encoding="utf-8",
    )
    res_zero = _run_pytest_subproc(
        tmp_path,
        (tf,),
        [
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=0",
            f"--pgdorm-sql-cov-report=json:{out_json}",
        ],
    )
    assert res_zero.returncode != 0
    assert "0 coverable SQL branches" in res_zero.stdout
    summary = json.loads(out_json.read_text(encoding="utf-8"))["summary"]
    assert (summary["total_branches"], summary["unprobeable_queries"]) == (0, 1)

    res_pos = _run_pytest_subproc(
        tmp_path, (tf,), ["--pgdorm-sql-cov", "--pgdorm-sql-cov-fail-under=1"]
    )
    assert res_pos.returncode != 0
    assert "0 coverable SQL branches" in res_pos.stdout
