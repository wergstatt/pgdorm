"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

import asyncio
import contextvars
import importlib
import json
import subprocess
import sys
from collections.abc import Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Protocol, cast

import pytest

import pgdorm as pgd
from pgdorm.query import Executable
from pgdorm.query._internal import compile_statement, extract_not_null_cols
from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    sql_coverage,
)
from tests.test_support.dorm import Dormitory, Guest, Room
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyWorkerNode,
    _load_plugin_module,
    _make_config,
    _subprocess_env_without_cov,
)

pytestmark = pytest.mark.unit


def _load_plugin() -> Any:
    return _load_plugin_module(cast(pytest.Config, None))


class _CovStateProto(Protocol):
    active: int
    session: SqlCoverageRecorder | None


class _PendingProbeProto(Protocol):
    @property
    def probe(self) -> Any: ...
    @property
    def targets(self) -> tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]: ...


class _SqlCovInternalProto(Protocol):
    _STATE: _CovStateProto
    _SCOPED_RECORDERS: ContextVar[tuple[SqlCoverageRecorder, ...]]
    CoverageSchemaSpec: Any

    def prepare_query_probe(
        self,
        stmt: Executable[object] | None,
        compiled: Any,
    ) -> tuple[Any, _PendingProbeProto | None]: ...


class _SqlCovFacade:
    def __init__(self) -> None:
        rec = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
        cov = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
        runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
        self._STATE = cov._STATE
        self._SCOPED_RECORDERS = cov._SCOPED_RECORDERS
        self.CoverageSchemaSpec = rec.CoverageSchemaSpec
        self.prepare_query_probe = runner.prepare_query_probe


def _load_sql_cov_internal() -> _SqlCovInternalProto:
    return cast(_SqlCovInternalProto, _SqlCovFacade())


def _build_many_arm_guest_case(arm_count: int) -> tuple[str, str, tuple[SqlBranch, ...]]:
    """Compile a Dormitory `CASE WHEN` query with `arm_count` arms + `ELSE`."""
    internal = _load_sql_cov_internal()
    arms = [(Guest.peanut_points == i, pgd.lit(f"tier_{i}")) for i in range(arm_count)]
    stmt = pgd.select(Guest).columns(Guest.guest_id, pgd.case(*arms, else_=pgd.lit("other")))
    compiled = compile_statement(stmt)
    spec = internal.CoverageSchemaSpec(not_null_cols=extract_not_null_cols(stmt))
    _, probe = compiled.attach_coverage_probe(spec)
    assert probe.unprobeable_reason is None
    ordered = sorted(probe.branches, key=lambda b: b.index)
    branches = tuple(
        SqlBranch(
            branch_id=b.branch_id,
            kind=SqlBranchKind(b.kind),
            outcome=b.outcome,
            sql_fragment=b.sql_fragment,
            description=b.description,
        )
        for b in ordered
    )
    return f"{compiled.shape_hash:016x}", compiled.sql, branches


def _mask_from_bits(bits: Sequence[int]) -> int:
    mask = 0
    for b in bits:
        mask |= 1 << b
    return mask


def _counts_from_bits(total: int, bits: Sequence[int]) -> tuple[int, ...]:
    counts = [0] * total
    for b in bits:
        counts[b] += 1
    return tuple(counts)


def test_over_64_branch_dormitory_case_roundtrip_xdist_and_merge(tmp_path: Path) -> None:
    shape_hash, sql, branches = _build_many_arm_guest_case(75)
    assert len(branches) == 76

    bits_a = (0, 63, 64, 65, 70)
    bits_b = (1, 64, 71, 75)
    mask_a = _mask_from_bits(bits_a)
    mask_b = _mask_from_bits(bits_b)
    assert mask_a >= (1 << 65)
    assert mask_b >= (1 << 75)

    r_a = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash=shape_hash,
                sql=sql,
                branches=branches,
                hit_mask=mask_a,
                hit_counts=_counts_from_bits(len(branches), bits_a),
                executions=2,
            ),
        )
    )
    r_b = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash=shape_hash,
                sql=sql,
                branches=branches,
                hit_mask=mask_b,
                hit_counts=_counts_from_bits(len(branches), bits_b),
                executions=3,
            ),
        )
    )

    # Round-trip through xdist payload, JSON text, and multi-file merge.
    rt_a = SqlCoverageReport.from_payload(r_a.to_payload())
    rt_b = SqlCoverageReport.from_json(r_b.to_json())
    assert rt_a.queries[0].hit_mask == mask_a
    assert rt_b.queries[0].hit_mask == mask_b

    merged = rt_a.merge(rt_b)
    expected_mask = mask_a | mask_b
    q = merged.queries[0]
    assert q.hit_mask == expected_mask
    assert q.total_count == 76
    assert q.covered_count == 8
    assert q.hit_counts[64] == 2
    assert q.hit_counts[75] == 1
    assert q.hit_counts[74] == 0
    assert q.executions == 5

    # Round-trip merged >64-bit report via plugin xdist worker handoff + JSON file.
    plugin = _load_plugin()
    internal = _load_sql_cov_internal()
    out_json = tmp_path / "large-mask.json"
    cfg = _make_config(plugin, ["--pgdorm-sql-cov", f"--pgdorm-sql-cov-report=json:{out_json}"])
    prior_session = internal._STATE.session
    try:
        plugin.pytest_configure(cfg)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg, workeroutput={"pgdorm_sql_cov": r_a.to_payload()}, worker_id="gw0"
            ),
            None,
        )
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg, workeroutput={"pgdorm_sql_cov": r_b.to_payload()}, worker_id="gw1"
            ),
            None,
        )
        plugin.pytest_sessionfinish(_DummySession(cfg))
        plugin.pytest_unconfigure(cfg)
    finally:
        if prior_session is not None:
            prior_session.install_session()

    loaded = SqlCoverageReport.from_json(out_json.read_text(encoding="utf-8"))
    assert loaded.queries[0].hit_mask == expected_mask
    assert loaded.covered_branches == 8
    assert loaded.total_branches == 76


def test_over_128_branch_dormitory_case_all_bits_preserved() -> None:
    shape_hash, sql, branches = _build_many_arm_guest_case(135)
    assert len(branches) == 136

    full_mask = (1 << 136) - 1
    rep = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash=shape_hash,
                sql=sql,
                branches=branches,
                hit_mask=full_mask,
                hit_counts=tuple(1 for _ in range(136)),
                executions=136,
            ),
        )
    )
    rt = SqlCoverageReport.from_json(rep.to_json())
    assert rt.queries[0].hit_mask == full_mask
    assert rt.covered_branches == 136
    assert rt.total_branches == 136
    rt.assert_min_coverage(100.0)


# ---------------------------------------------------------------------------
# Vector 2: Concurrency, ContextVar nesting & recorder lifecycle
# ---------------------------------------------------------------------------


async def test_concurrent_asyncio_tasks_contextvar_isolation_with_session_recorder() -> None:
    internal = _load_sql_cov_internal()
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
            branch_count = len(pending.probe.branches)
            arm_idx = (idx // len(stmts)) % branch_count
            hits = [i == arm_idx for i in range(branch_count)]
            for rec, cs in pending.targets:
                rec._record_probe(pending, cs, hits, None)  # ty: ignore[invalid-argument-type]
            await asyncio.sleep(0)
            return cov.report()

    try:
        task_reports = await asyncio.gather(*(_worker(i) for i in range(8)))

        # Each sibling task must record ONLY its own single query shape with zero cross-talk.
        for idx, rep in enumerate(task_reports):
            expected_hash = f"{compile_statement(stmts[idx % len(stmts)]).shape_hash:016x}"
            assert [q.shape_hash for q in rep.queries] == [expected_hash]
            assert rep.queries[0].executions == 1
            assert rep.covered_branches == 1

        # Session recorder must aggregate all 8 concurrent executions with both arms per shape.
        sess_report = session_rec.report()
        assert len(sess_report.queries) == 4
        assert sum(q.executions for q in sess_report.queries) == 8
        for q in sess_report.queries:
            assert q.executions == 2
            assert q.covered_count == 2

        # Nested scopes + re-entering installed session recorder must not double-record.
        stmt = stmts[0]
        compiled = compile_statement(stmt)
        with sql_coverage() as outer, sql_coverage() as inner, session_rec:
            _, pending = internal.prepare_query_probe(stmt, compiled)
            assert pending is not None
            target_recs = [r for r, _ in pending.targets]
            assert target_recs.count(session_rec) == 1
            assert outer in target_recs
            assert inner in target_recs
    finally:
        session_rec.uninstall_session()
        if prior_session is not None:
            prior_session.install_session()


def test_out_of_order_recorder_exit_must_not_leak_contextvar() -> None:
    internal = _load_sql_cov_internal()
    saved_scoped = internal._SCOPED_RECORDERS.get()
    saved_active = internal._STATE.active
    r1 = SqlCoverageRecorder()
    r2 = SqlCoverageRecorder()
    try:
        r1.__enter__()
        r2.__enter__()
        r1.__exit__(None, None, None)
        r2.__exit__(None, None, None)
        assert internal._SCOPED_RECORDERS.get() == saved_scoped
    finally:
        internal._SCOPED_RECORDERS.set(saved_scoped)
        internal._STATE.active = saved_active


def test_cross_context_recorder_exit_must_not_leak_active_counter() -> None:
    internal = _load_sql_cov_internal()
    saved_scoped = internal._SCOPED_RECORDERS.get()
    saved_active = internal._STATE.active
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
        "def test_healthy() -> None:\n"
        "    assert True\n"
        "def test_crash_worker() -> None:\n"
        "    os._exit(1)\n",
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
    assert out_json.is_file()
    parsed = json.loads(out_json.read_text(encoding="utf-8"))
    assert parsed["schema_version"] == 1


def test_compound_expr_preserves_subquery_not_null_metadata() -> None:
    sub_dorm = pgd.select(Dormitory).where(Dormitory.code == "LIS")
    sub_room = pgd.select(Room).where(Room.number == "101")
    sub_scalar = pgd.select(Room).columns(pgd.count()).where(Room.floor > 0)

    compound_and = pgd.select(Guest).where((Guest.peanut_points > 0) & pgd.exists(sub_dorm))
    assert "dormitory" in dict(extract_not_null_cols(compound_and))

    compound_or = pgd.select(Guest).where((Guest.peanut_points > 0) | pgd.exists(sub_room))
    assert "room" in dict(extract_not_null_cols(compound_or))

    negated = pgd.select(Guest).where(~pgd.exists(sub_dorm))
    assert "dormitory" in dict(extract_not_null_cols(negated))

    bool_helpers = pgd.select(Guest).where(
        pgd.and_(Guest.peanut_points > 0, pgd.or_(pgd.exists(sub_dorm), pgd.exists(sub_room)))
    )
    assert {"dormitory", "room"} <= set(dict(extract_not_null_cols(bool_helpers)))

    scalar_cmp = pgd.select(Guest).where(Guest.peanut_points > pgd.subquery(sub_scalar))
    assert "room" in dict(extract_not_null_cols(scalar_cmp))

    case_sub = pgd.select(Guest).where(
        pgd.case((pgd.exists(sub_dorm), pgd.lit(1)), else_=pgd.lit(0)) == 1
    )
    assert "dormitory" in dict(extract_not_null_cols(case_sub))

    upd_sub = pgd.update(Guest).set(peanut_points=1).where(pgd.exists(sub_dorm))
    assert "dormitory" in dict(extract_not_null_cols(upd_sub))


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
            "]\n"
            "FROM desk.guest"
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
    assert "-- [ 1] HIT" in formatted
    assert "-- [ 2] MISS" in formatted
    assert "(always true)" in formatted
    assert "SKIP: unprobeable (volatile_function:random)" in formatted
    assert "SKIP: unprobeable (volatile_function:uuidv7, ack: live health probe)" in formatted

    parsed = probes.parse_probes("demo", formatted)
    assert parsed.covered == 1
    assert parsed.total == 2
    assert parsed.n_queries == 3
    assert len(parsed.blocks) == 3

    found = probes.find_query(parsed, "demo.q1")
    assert found is not None
    assert "SELECT ARRAY[" in found.text
    assert probes.find_query(parsed, "nonexistent_tag") is None

    body, summary = probes.render_book_probes(parsed)
    assert "1/2 branches (50.0%) across 3 queries" in summary
    assert "-- ══ query 1" in body

    with pytest.raises(ValueError, match="missing `-- summary:`"):
        probes.parse_probes("bad", "-- no summary header\n")
