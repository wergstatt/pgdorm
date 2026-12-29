"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

import asyncio
import contextvars
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement, extract_coverage_cols
from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCoverageRecorder,
    SqlCoverageReport,
    sql_coverage,
)
from tests.test_support.dorm import Dormitory, Guest, Room
from tests.test_support.sql_cov_helpers import make_query
from tests.unit.testing._plugin_helpers import _subprocess_env_without_cov
from tests.unit.testing._sql_cov_helpers import (
    load_plugin,
    load_sql_cov_internal,
    run_plugin_session,
)

pytestmark = pytest.mark.unit


def _build_many_arm_guest_case(arm_count: int) -> tuple[str, str, tuple[SqlBranch, ...]]:
    internal = load_sql_cov_internal()
    arms = [(Guest.peanut_points == i, pgd.lit(f"tier_{i}")) for i in range(arm_count)]
    stmt = pgd.select(Guest).columns(Guest.guest_id, pgd.case(*arms, else_=pgd.lit("other")))
    compiled = compile_statement(stmt)
    spec = internal.CoverageSchemaSpec(not_null_cols=extract_coverage_cols(stmt)[0])
    _, probe = compiled.attach_coverage_probe(spec)
    assert probe.unprobeable_reason is None
    branches = tuple(
        SqlBranch(
            branch_id=b.branch_id,
            kind=SqlBranchKind(b.kind),
            outcome=b.outcome,
            sql_fragment=b.sql_fragment,
            description=b.description,
        )
        for b in sorted(probe.branches, key=lambda b: b.index)
    )
    return f"{compiled.shape_hash:016x}", compiled.sql, branches


def _mask_and_counts(total: int, bits: Sequence[int]) -> tuple[int, tuple[int, ...]]:
    mask = 0
    counts = [0] * total
    for b in bits:
        mask |= 1 << b
        counts[b] += 1
    return mask, tuple(counts)


def test_over_64_branch_dormitory_case_roundtrip_xdist_and_merge(tmp_path: Path) -> None:
    shape_hash, sql, branches = _build_many_arm_guest_case(75)
    assert len(branches) == 76
    mask_a, counts_a = _mask_and_counts(76, (0, 63, 64, 65, 70))
    mask_b, counts_b = _mask_and_counts(76, (1, 64, 71, 75))
    assert mask_a >= (1 << 65)
    assert mask_b >= (1 << 75)

    r_a = SqlCoverageReport(
        queries=(
            make_query(
                shape_hash,
                sql,
                branches=branches,
                hit_mask=mask_a,
                hit_counts=counts_a,
                executions=2,
            ),
        )
    )
    r_b = SqlCoverageReport(
        queries=(
            make_query(
                shape_hash,
                sql,
                branches=branches,
                hit_mask=mask_b,
                hit_counts=counts_b,
                executions=3,
            ),
        )
    )
    rt_a, rt_b = (
        SqlCoverageReport.from_payload(r_a.to_payload()),
        SqlCoverageReport.from_json(r_b.to_json()),
    )
    assert (rt_a.queries[0].hit_mask, rt_b.queries[0].hit_mask) == (mask_a, mask_b)

    merged = rt_a.merge(rt_b)
    q, expected_mask = merged.queries[0], mask_a | mask_b
    assert (q.hit_mask, q.total_count, q.covered_count, q.executions) == (expected_mask, 76, 8, 5)
    assert (q.hit_counts[64], q.hit_counts[75], q.hit_counts[74]) == (2, 1, 0)

    out_json = tmp_path / "large-mask.json"
    run_plugin_session(
        load_plugin(),
        ["--pgdorm-sql-cov", f"--pgdorm-sql-cov-report=json:{out_json}"],
        [
            ("gw0", {"pgdorm_sql_cov": r_a.to_payload()}, None),
            ("gw1", {"pgdorm_sql_cov": r_b.to_payload()}, None),
        ],
    )
    loaded = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert (loaded.queries[0].hit_mask, loaded.covered_branches, loaded.total_branches) == (
        expected_mask,
        8,
        76,
    )


def test_over_128_branch_dormitory_case_all_bits_preserved() -> None:
    shape_hash, sql, branches = _build_many_arm_guest_case(135)
    full_mask = (1 << 136) - 1
    rep = SqlCoverageReport(
        queries=(
            make_query(shape_hash, sql, branches=branches, hit_mask=full_mask, executions=136),
        )
    )
    rt = SqlCoverageReport.from_json(rep.to_json())
    assert (len(branches), rt.queries[0].hit_mask, rt.covered_branches, rt.total_branches) == (
        136,
        full_mask,
        136,
        136,
    )
    rt.assert_min_coverage(100.0)


async def test_concurrent_asyncio_tasks_contextvar_isolation_with_session_recorder() -> None:
    internal = load_sql_cov_internal()
    prior_session = internal._STATE.session
    session_rec = SqlCoverageRecorder()
    session_rec.install_session()
    stmts = (
        pgd.select(Guest).where(Guest.country == "PT"),
        pgd.select(Room).where(Room.max_guests > 2),
        pgd.select(Dormitory).where(Dormitory.code == "A"),
        pgd.select(Guest).where(Guest.peanut_points > 50),
    )

    async def _worker(idx: int) -> SqlCoverageReport:
        stmt = stmts[idx % len(stmts)]
        compiled = compile_statement(stmt)
        with sql_coverage() as cov:
            _, pending = internal.prepare_query_probe(stmt, compiled)
            await asyncio.sleep(0)
            assert pending is not None
            n_br = len(pending.probe.branches)
            hits = [i == (idx // len(stmts)) % n_br for i in range(n_br)]
            for rec, cs in pending.targets:
                rec._record_probe(pending, cs, hits, None)  # ty: ignore[invalid-argument-type]
            await asyncio.sleep(0)
            return cov.report()

    try:
        task_reports = await asyncio.gather(*(_worker(i) for i in range(8)))
        for idx, rep in enumerate(task_reports):
            expected_hash = f"{compile_statement(stmts[idx % len(stmts)]).shape_hash:016x}"
            assert (
                [q.shape_hash for q in rep.queries],
                rep.queries[0].executions,
                rep.covered_branches,
            ) == ([expected_hash], 1, 1)

        sess_report = session_rec.report()
        assert len(sess_report.queries) == 4
        assert sum(q.executions for q in sess_report.queries) == 8
        assert all((q.executions, q.covered_count) == (2, 2) for q in sess_report.queries)

        compiled = compile_statement(stmts[0])
        with sql_coverage() as outer, sql_coverage() as inner, session_rec:
            _, pending = internal.prepare_query_probe(stmts[0], compiled)
            assert pending is not None
            target_recs = [r for r, _ in pending.targets]
            assert target_recs.count(session_rec) == 1
            assert outer in target_recs
            assert inner in target_recs
    finally:
        session_rec.uninstall_session()
        if prior_session is not None:
            prior_session.install_session()


def test_out_of_order_and_cross_context_recorder_exit_do_not_leak() -> None:
    internal = load_sql_cov_internal()
    saved_scoped, saved_active = internal._SCOPED_RECORDERS.get(), internal._STATE.active
    r1, r2 = SqlCoverageRecorder(), SqlCoverageRecorder()
    try:
        r1.__enter__()
        r2.__enter__()
        r1.__exit__(None, None, None)
        r2.__exit__(None, None, None)
        assert internal._SCOPED_RECORDERS.get() == saved_scoped
    finally:
        internal._SCOPED_RECORDERS.set(saved_scoped)
        internal._STATE.active = saved_active

    rec = SqlCoverageRecorder()
    try:
        rec.__enter__()
        with pytest.raises(ValueError, match="different Context"):
            contextvars.copy_context().run(rec.__exit__, None, None, None)
        assert internal._STATE.active == saved_active
    finally:
        internal._SCOPED_RECORDERS.set(saved_scoped)
        internal._STATE.active = saved_active


def test_xdist_worker_crash_surfaces_incomplete_worker_warning(tmp_path: Path) -> None:
    crash_test = tmp_path / "test_worker_crash.py"
    crash_test.write_text(
        "import os\n"
        "def test_healthy() -> None: assert True\n"
        "def test_crash_worker() -> None: os._exit(1)\n",
        encoding="utf-8",
    )
    out_json = tmp_path / "crash-cov.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n",
            "2",
            "-o",
            "addopts=-q",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=0",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            "--pgdorm-sql-cov-report=term",
            str(crash_test),
        ],
        env=_subprocess_env_without_cov(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "WARNING: incomplete xdist SQL coverage worker" in proc.stdout
    assert json.loads(out_json.read_text(encoding="utf-8"))["schema_version"] == 1


def test_compound_expr_preserves_subquery_not_null_metadata() -> None:
    sub_dorm = pgd.select(Dormitory).where(Dormitory.code == "LIS")
    sub_room = pgd.select(Room).where(Room.number == "101")
    sub_scalar = pgd.select(Room).columns(pgd.fn.count()).where(Room.floor > 0)
    for stmt, expected in (
        (pgd.select(Guest).where((Guest.peanut_points > 0) & pgd.exists(sub_dorm)), {"dormitory"}),
        (pgd.select(Guest).where((Guest.peanut_points > 0) | pgd.exists(sub_room)), {"room"}),
        (pgd.select(Guest).where(~pgd.exists(sub_dorm)), {"dormitory"}),
        (
            pgd.select(Guest).where(
                pgd.and_(
                    Guest.peanut_points > 0, pgd.or_(pgd.exists(sub_dorm), pgd.exists(sub_room))
                )
            ),
            {"dormitory", "room"},
        ),
        (pgd.select(Guest).where(Guest.peanut_points > pgd.subquery(sub_scalar)), {"room"}),
        (
            pgd.select(Guest).where(
                pgd.case((pgd.exists(sub_dorm), pgd.lit(1)), else_=pgd.lit(0)) == 1
            ),
            {"dormitory"},
        ),
        (pgd.update(Guest).set(peanut_points=1).where(pgd.exists(sub_dorm)), {"dormitory"}),
    ):
        assert expected <= set(dict(extract_coverage_cols(stmt)[0]))


def test_docsgen_probes_format_parse_find_and_render() -> None:
    from docsgen import probes

    q_probed = probes.ProbeQuery(
        label="examples/demo.py:10 (run_demo) [demo.q1]",
        op_tag="demo.q1",
        covered=1,
        total=2,
        executions=1,
        timing="read_only",
        app_sql="SELECT guest_id\nFROM desk.guest\nWHERE email = $1",
        branches=(
            probes.ProbeBranch(
                index=1,
                hit=True,
                hit_count=1,
                kind="where_predicate",
                outcome="true",
                sql_fragment="email = $1",
            ),
            probes.ProbeBranch(
                index=2,
                hit=False,
                hit_count=0,
                kind="where_predicate",
                outcome="false",
                sql_fragment="email = $1",
                diagnosis="always true",
            ),
        ),
        probe_sql=(
            "SELECT ARRAY[\n"
            "  count(*) FILTER (WHERE (email = $1) IS TRUE) > 0,\n"
            "  count(*) FILTER (WHERE (email = $2) IS FALSE) > 0\n"
            "]\nFROM desk.guest"
        ),
    )
    q_skip = probes.ProbeQuery(
        label="examples/demo.py:20 (run_demo)",
        op_tag=None,
        covered=0,
        total=0,
        executions=1,
        timing=None,
        app_sql="SELECT random()",
        branches=(),
        probe_sql=None,
        unprobeable_reason="volatile_function:random",
    )
    q_skip_ack = probes.ProbeQuery(
        label="examples/demo.py:25 (run_demo)",
        op_tag=None,
        covered=0,
        total=0,
        executions=1,
        timing=None,
        app_sql="SELECT uuidv7()",
        branches=(),
        probe_sql=None,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="live health probe",
    )
    formatted = probes.format_probes("demo", (q_probed, q_skip, q_skip_ack), unprobeable=2)
    for token in (
        "-- [ 1] HIT",
        "-- [ 2] MISS",
        "(always true)",
        "SKIP: unprobeable (volatile_function:random)",
        "SKIP: unprobeable (volatile_function:uuidv7, ack: live health probe)",
    ):
        assert token in formatted

    parsed = probes.parse_probes("demo", formatted)
    assert (parsed.covered, parsed.total, parsed.n_queries, len(parsed.blocks)) == (1, 2, 3, 3)
    found = probes.find_query(parsed, "demo.q1")
    assert found is not None
    assert "SELECT ARRAY[" in found.text
    assert probes.find_query(parsed, "nonexistent_tag") is None
    body, summary = probes.render_book_probes(parsed)
    assert "1/2 branches (50.0%) across 3 queries" in summary
    assert "-- ══ query 1" in body
    with pytest.raises(ValueError, match="missing `-- summary:`"):
        probes.parse_probes("bad", "-- no summary header\n")
