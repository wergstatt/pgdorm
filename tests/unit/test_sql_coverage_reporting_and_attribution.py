"""Unit tests for SQL AST branch coverage reporting, merge invariants, and callsite attribution."""

import argparse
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
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

import pgdorm as pg
from pgdorm.query import Executable, compile_statement, extract_not_null_cols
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

pytestmark = pytest.mark.unit


class _PluginProto(Protocol):
    def pytest_addoption(self, parser: pytest.Parser) -> None: ...
    def pytest_configure(self, config: pytest.Config) -> None: ...
    def pytest_testnodedown(self, node: object, error: object) -> None: ...
    def pytest_sessionfinish(self, session: object) -> None: ...
    def pytest_terminal_summary(self, terminalreporter: object, config: pytest.Config) -> None: ...
    def pytest_unconfigure(self, config: pytest.Config) -> None: ...


class _OptionGroupStub:
    def __init__(self, parser: _ParserStub) -> None:
        self._parser = parser

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._parser.addoption(*opts, **kwargs)


class _ParserStub:
    def __init__(self) -> None:
        self._ap = argparse.ArgumentParser(add_help=False)

    def getgroup(self, _name: str, _description: str = "") -> _OptionGroupStub:
        return _OptionGroupStub(self)

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._ap.add_argument(*opts, **kwargs)

    def parse(self, args: list[str]) -> object:
        ns, _ = self._ap.parse_known_args(args)
        return ns


class _DummySession:
    def __init__(self, config: pytest.Config, exitstatus: int = pytest.ExitCode.OK) -> None:
        self.config = config
        self.exitstatus = exitstatus


class _DummyTerminalReporter:
    def __init__(self) -> None:
        self.sections: list[str] = []
        self.lines: list[tuple[str, dict[str, object]]] = []

    def section(self, title: str, sep: str = "=") -> None:
        self.sections.append(f"{sep}:{title}")

    def write_line(self, line: str, **markup: object) -> None:
        self.lines.append((line, markup))


class _DummyGateway:
    def __init__(self, worker_id: str) -> None:
        self.id = worker_id


class _DummyWorkerNode:
    def __init__(
        self,
        config: object,
        *,
        workeroutput: object = None,
        worker_id: str = "gw0",
    ) -> None:
        self.config = config
        self.workeroutput = workeroutput
        self.gateway = _DummyGateway(worker_id)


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


def _load_plugin() -> _PluginProto:
    return cast(_PluginProto, importlib.import_module("pgdorm.testing._pytest_plugin"))


def _load_sql_cov_internal() -> _SqlCovInternalProto:
    return cast(_SqlCovInternalProto, importlib.import_module("pgdorm.runtime._sql_cov"))


def _make_config(plugin: _PluginProto, args: list[str]) -> pytest.Config:
    cfg = pytest.Config.fromdictargs({}, args)
    parser = _ParserStub()
    plugin.pytest_addoption(cast(pytest.Parser, parser))
    ns = parser.parse(args)
    for key, val in vars(ns).items():
        setattr(cfg.option, key, val)
    return cfg


def _build_many_arm_guest_case(arm_count: int) -> tuple[str, str, tuple[SqlBranch, ...]]:
    """Compile a Dormitory `CASE WHEN` query with `arm_count` arms + `ELSE`."""
    internal = _load_sql_cov_internal()
    arms = [(Guest.peanut_points == i, pg.lit(f"tier_{i}")) for i in range(arm_count)]
    stmt = pg.select(Guest).columns(Guest.guest_id, pg.case(*arms, else_=pg.lit("other")))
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


def _sample_branch(idx: int, *, outcome: str = "true") -> SqlBranch:
    return SqlBranch(
        branch_id=f"b{idx}",
        kind=SqlBranchKind.CASE_ARM,
        outcome=outcome,
        sql_fragment=f"peanut_points = {idx}",
        description=f"CASE arm {idx}",
    )


def _query_payload(
    *,
    shape_hash: str = "deadbeef00000001",
    branch_count: int = 2,
    hit_mask_hex: str = "0",
    hit_counts: list[int] | None = None,
    executions: int = 1,
) -> dict[str, object]:
    return {
        "shape_hash": shape_hash,
        "sql": "SELECT guest_id FROM ops.guest",
        "op_tag": None,
        "callsites": [],
        "branches": [
            {
                "branch_id": f"b{i}",
                "kind": "case_arm",
                "outcome": f"when[{i}]",
                "sql_fragment": f"peanut_points = {i}",
                "description": f"arm {i}",
            }
            for i in range(branch_count)
        ],
        "hit_mask_hex": hit_mask_hex,
        "hit_counts": [0] * branch_count if hit_counts is None else hit_counts,
        "executions": executions,
        "unprobeable_reason": None,
        "probe_errors": [],
    }


# ---------------------------------------------------------------------------
# Vector 1: >64-branch Dormitory queries (zero 64-bit truncation)
# ---------------------------------------------------------------------------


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
        pg.select(Guest).where(Guest.country == "PT"),
        pg.select(Room).where(Room.max_guests > 2),
        pg.select(Dormitory).where(Dormitory.code == "A"),
        pg.select(Guest).where(Guest.peanut_points > 50),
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


# ---------------------------------------------------------------------------
# Vector 3: Attribution, --pgdorm-sql-cov-source & PreparedQuery / BoundQuery
# ---------------------------------------------------------------------------


def test_sources_resolution_symlinks_sibling_prefix_and_missing_modules(tmp_path: Path) -> None:
    real_app = tmp_path / "real_app"
    real_app.mkdir()
    real_q = (real_app / "queries.py").resolve()
    real_q.write_text("# queries\n", encoding="utf-8")

    sibling_app = tmp_path / "real_app_extra"
    sibling_app.mkdir()
    sibling_q = (sibling_app / "queries.py").resolve()
    sibling_q.write_text("# sibling\n", encoding="utf-8")

    link_app = tmp_path / "linked_app"
    link_app.symlink_to(real_app)

    cs_real = SqlCallsite(file=str(real_q), line=1, function="q")
    cs_sibling = SqlCallsite(file=str(sibling_q), line=1, function="q")

    rec_link = SqlCoverageRecorder(sources=(str(link_app),))
    assert rec_link._match_callsites(cs_real, None) == (cs_real,)
    assert rec_link._match_callsites(cs_sibling, None) is None

    rec_missing = SqlCoverageRecorder(sources=("definitely_nonexistent_pkg_987654",))
    assert rec_missing._match_callsites(cs_real, None) is None


def test_relative_source_path_respects_cwd_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"
    (run1 / "rel_cov_app").mkdir(parents=True)
    (run2 / "rel_cov_app").mkdir(parents=True)
    q1 = (run1 / "rel_cov_app" / "queries.py").resolve()
    q2 = (run2 / "rel_cov_app" / "queries.py").resolve()
    q1.write_text("# 1\n", encoding="utf-8")
    q2.write_text("# 2\n", encoding="utf-8")

    monkeypatch.chdir(run1)
    rec1 = SqlCoverageRecorder(sources=("rel_cov_app",))
    assert rec1._match_callsites(SqlCallsite(file=str(q1), line=1, function="f"), None) is not None

    monkeypatch.chdir(run2)
    rec2 = SqlCoverageRecorder(sources=("rel_cov_app",))
    assert rec2._match_callsites(SqlCallsite(file=str(q2), line=1, function="f"), None) is not None
    assert rec2._match_callsites(SqlCallsite(file=str(q1), line=1, function="f"), None) is None


def test_prepared_callable_defined_in_module_a_attributed_when_run_in_module_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_a = tmp_path / "adv_pkg_callable_a"
    pkg_a.mkdir()
    (pkg_a / "__init__.py").write_text("", encoding="utf-8")
    queries_py = pkg_a / "queries.py"
    queries_py.write_text(
        "import pgdorm as pg\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_GUEST_FN = pg.prepare(\n"
        "    lambda email: pg.select(Guest).where(Guest.email == email)\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_callable_a.queries")
        bound = mod_a.FIND_GUEST_FN.bind("jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(sources=("adv_pkg_callable_a",)) as cov:
            _, pending = _load_sql_cov_internal().prepare_query_probe(bound, compiled)
            assert pending is not None
            assert len(pending.targets) == 1
            rec, callsites = pending.targets[0]
            assert rec is cov
            assert len(callsites) == 1
            assert Path(callsites[0].file).resolve() == queries_py.resolve()
    finally:
        for key in list(sys.modules):
            if key == "adv_pkg_callable_a" or key.startswith("adv_pkg_callable_a."):
                sys.modules.pop(key, None)


def test_prepared_statement_defined_in_module_a_attributed_when_run_in_module_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_a = tmp_path / "adv_pkg_stmt_a"
    pkg_a.mkdir()
    (pkg_a / "__init__.py").write_text("", encoding="utf-8")
    queries_py = pkg_a / "queries.py"
    queries_py.write_text(
        "import pgdorm as pg\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_GUEST_STMT = pg.prepare(\n"
        "    pg.select(Guest).where(Guest.email == pg.param('email', str))\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_stmt_a.queries")
        bound = mod_a.FIND_GUEST_STMT.bind(email="jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(sources=("adv_pkg_stmt_a",)) as cov:
            _, pending = _load_sql_cov_internal().prepare_query_probe(bound, compiled)
            assert pending is not None
            assert any(
                rec is cov and Path(cs[0].file).resolve() == queries_py.resolve()
                for rec, cs in pending.targets
                if cs
            )
    finally:
        for key in list(sys.modules):
            if key == "adv_pkg_stmt_a" or key.startswith("adv_pkg_stmt_a."):
                sys.modules.pop(key, None)


def test_prepared_decorated_callable_unwraps_to_defining_module_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_mod = tmp_path / "adv_dec_helper.py"
    dec_mod.write_text(
        "import functools\n"
        "def tag_factory(fn):\n"
        "    @functools.wraps(fn)\n"
        "    def _wrapped(*args, **kwargs):\n"
        "        return fn(*args, **kwargs)\n"
        "    return _wrapped\n",
        encoding="utf-8",
    )
    pkg_a = tmp_path / "adv_pkg_dec_a"
    pkg_a.mkdir()
    (pkg_a / "__init__.py").write_text("", encoding="utf-8")
    queries_py = pkg_a / "queries.py"
    queries_py.write_text(
        "import pgdorm as pg\n"
        "from adv_dec_helper import tag_factory\n"
        "from tests.test_support.dorm import Guest\n"
        "@tag_factory\n"
        "def _find_guest(email):\n"
        "    return pg.select(Guest).where(Guest.email == email)\n"
        "FIND_GUEST_DEC = pg.prepare(_find_guest)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_dec_a.queries")
        bound = mod_a.FIND_GUEST_DEC.bind("jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(sources=("adv_pkg_dec_a",)):
            _, pending = _load_sql_cov_internal().prepare_query_probe(bound, compiled)
            assert pending is not None
            assert any(
                Path(cs[0].file).resolve() == queries_py.resolve()
                for _, cs in pending.targets
                if cs
            )
    finally:
        for key in list(sys.modules):
            if key in ("adv_dec_helper", "adv_pkg_dec_a") or key.startswith("adv_pkg_dec_a."):
                sys.modules.pop(key, None)


# ---------------------------------------------------------------------------
# Vector 4: Malformed JSON/payloads, merge mismatches, CLI, xdist & pytest-cov
# ---------------------------------------------------------------------------


def test_from_json_and_from_payload_reject_corrupt_syntax_and_invalid_values() -> None:
    for bad_json in ("", "{truncated", "null", "123", '"hello"', "[]"):
        with pytest.raises((ValueError, TypeError)):
            SqlCoverageReport.from_json(bad_json)

    # Non-hex hit_mask_hex and unknown SqlBranchKind raise ValueError.
    with pytest.raises(ValueError, match="invalid literal"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(hit_mask_hex="zzzz")]}
        )

    bad_kind_q = _query_payload()
    bad_kind_q["branches"] = [
        {
            "branch_id": "b0",
            "kind": "not_a_real_kind",
            "outcome": "true",
            "sql_fragment": "x",
            "description": "x",
        }
    ]
    with pytest.raises(ValueError, match="not_a_real_kind"):
        SqlCoverageReport.from_payload({"schema_version": 1, "queries": [bad_kind_q]})


def test_from_payload_rejects_negative_hit_mask_hex() -> None:
    payload = {
        "schema_version": 1,
        "queries": [_query_payload(branch_count=10, hit_mask_hex="-1", hit_counts=[0] * 10)],
    }
    with pytest.raises(ValueError, match="hit_mask"):
        SqlCoverageReport.from_payload(payload)


def test_from_json_rejects_missing_queries_and_unsupported_schema_version() -> None:
    with pytest.raises((KeyError, ValueError)):
        SqlCoverageReport.from_json("{}")
    with pytest.raises(ValueError, match="schema_version"):
        SqlCoverageReport.from_json('{"schema_version": 999, "queries": []}')


def test_from_payload_rejects_negative_counts_and_hit_counts_length_mismatch() -> None:
    with pytest.raises(ValueError, match="executions"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(executions=-5)]}
        )
    with pytest.raises(ValueError, match="hit_counts"):
        SqlCoverageReport.from_payload(
            {"schema_version": 1, "queries": [_query_payload(branch_count=2, hit_counts=[-1, 0])]}
        )
    with pytest.raises(ValueError, match="hit_counts"):
        SqlCoverageReport.from_payload(
            {
                "schema_version": 1,
                "queries": [_query_payload(branch_count=4, hit_counts=[1, 0])],
            }
        )


def test_from_payload_duplicate_shape_hash_must_not_lose_coverage_on_merge() -> None:
    payload = {
        "schema_version": 1,
        "queries": [
            _query_payload(
                shape_hash="dup001", branch_count=2, hit_mask_hex="1", hit_counts=[1, 0]
            ),
            _query_payload(
                shape_hash="dup001", branch_count=2, hit_mask_hex="2", hit_counts=[0, 1]
            ),
        ],
    }
    parsed = SqlCoverageReport.from_payload(payload)
    merged = parsed.merge(SqlCoverageReport())
    assert parsed.total_branches == 2
    assert merged.covered_branches == 2


def test_merge_mismatched_branch_counts_on_same_shape_hash_raises() -> None:
    q2 = SqlQueryCoverage(
        shape_hash="mismatch00000001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(2)),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q5 = SqlQueryCoverage(
        shape_hash="mismatch00000001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(5)),
        hit_mask=0b11110,
        hit_counts=(0, 1, 1, 1, 1),
        executions=1,
    )
    with pytest.raises(ValueError, match="branch"):
        SqlCoverageReport(queries=(q2,)).merge(SqlCoverageReport(queries=(q5,)))


def test_merge_probeable_and_unprobeable_same_shape_hash_raises() -> None:
    q_ok = SqlQueryCoverage(
        shape_hash="probeconflict001",
        sql="SELECT guest_id FROM ops.guest",
        branches=tuple(_sample_branch(i) for i in range(2)),
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
    )
    q_skip = SqlQueryCoverage(
        shape_hash="probeconflict001",
        sql="SELECT guest_id FROM ops.guest",
        executions=1,
        unprobeable_reason="no_ast",
    )
    with pytest.raises(ValueError, match="unprobeable"):
        SqlCoverageReport(queries=(q_ok,)).merge(SqlCoverageReport(queries=(q_skip,)))


def test_fail_under_zero_vs_positive_on_empty_and_all_unprobeable_runs(tmp_path: Path) -> None:
    plugin = _load_plugin()
    all_unprobeable = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="unp0000000000001",
                sql="SELECT random()",
                executions=2,
                unprobeable_reason="volatile_function:random",
            ),
        )
    )
    assert all_unprobeable.total_branches == 0
    assert all_unprobeable.coverage_pct == 100.0

    prior_session = _load_sql_cov_internal()._STATE.session
    try:
        # --pgdorm-sql-cov-fail-under=0 passes on all-unprobeable run.
        cfg_zero = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=0"])
        plugin.pytest_configure(cfg_zero)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_zero,
                workeroutput={"pgdorm_sql_cov": all_unprobeable.to_payload()},
                worker_id="gw0",
            ),
            None,
        )
        sess_zero = _DummySession(cfg_zero)
        plugin.pytest_sessionfinish(sess_zero)
        assert sess_zero.exitstatus == pytest.ExitCode.OK
        plugin.pytest_unconfigure(cfg_zero)

        # --pgdorm-sql-cov-fail-under=0.1 fails on all-unprobeable run (0 coverable branches).
        cfg_pos = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=0.1"])
        plugin.pytest_configure(cfg_pos)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_pos,
                workeroutput={"pgdorm_sql_cov": all_unprobeable.to_payload()},
                worker_id="gw0",
            ),
            None,
        )
        sess_pos = _DummySession(cfg_pos)
        plugin.pytest_sessionfinish(sess_pos)
        assert sess_pos.exitstatus == pytest.ExitCode.TESTS_FAILED
        rep_pos = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(rep_pos, cfg_pos)
        assert any("0 coverable SQL branches" in ln for ln, _ in rep_pos.lines)
        plugin.pytest_unconfigure(cfg_pos)

        # Reject +/-inf on plugin CLI too.
        for bad in ("inf", "-inf"):
            bad_cfg = _make_config(plugin, [f"--pgdorm-sql-cov-fail-under={bad}"])
            with pytest.raises(pytest.UsageError):
                plugin.pytest_configure(bad_cfg)
    finally:
        if prior_session is not None:
            prior_session.install_session()

    # Same 0 vs >0 behavior in tools/sql_cov_combine.py.
    unp_file = tmp_path / "unprobeable.json"
    unp_file.write_text(all_unprobeable.to_json(), encoding="utf-8")
    assert combine_main([str(unp_file), "--fail-under", "0"]) == 0
    assert combine_main([str(unp_file), "--fail-under", "0.1"]) == 1


def test_assert_min_coverage_and_combine_reject_nan_and_out_of_range(tmp_path: Path) -> None:
    zero_cov = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="zero000000000001",
                sql="SELECT guest_id FROM ops.guest",
                branches=tuple(_sample_branch(i) for i in range(2)),
                hit_mask=0,
                hit_counts=(0, 0),
                executions=1,
            ),
        )
    )
    with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
        zero_cov.assert_min_coverage(float("nan"))

    p = tmp_path / "zero.json"
    p.write_text(zero_cov.to_json(), encoding="utf-8")
    for bad_threshold in (float("nan"), -5.0, 105.0):
        with pytest.raises(ValueError, match=r"between 0\.0 and 100\.0"):
            combine_sql_coverage([p], fail_under=bad_threshold)


def test_pytest_cov_and_pgdorm_sql_cov_together_clean_100_pct() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=-q",
            "--cov=pgdorm.runtime._sql_cov_report",
            "--cov-branch",
            "--cov-fail-under=100",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=0",
            "tests/unit/runtime/test_sql_coverage_unit.py",
            "tests/unit/runtime/test_sql_coverage_export_and_xdist.py",
            "tests/unit/runtime/test_sql_coverage_inspect.py",
            "tests/unit/test_sql_coverage_plugin.py",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + "\n" + proc.stderr
    assert proc.returncode == 0, combined
    assert "pgdorm SQL Branch Coverage" in proc.stdout
    assert "module-not-measured" not in combined
    assert "already-imported" not in combined
    assert "CoverageWarning" not in combined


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
    sub_dorm = pg.select(Dormitory).where(Dormitory.code == "LIS")
    sub_room = pg.select(Room).where(Room.number == "101")
    sub_scalar = pg.select(Room).columns(pg.count()).where(Room.floor > 0)

    compound_and = pg.select(Guest).where((Guest.peanut_points > 0) & pg.exists(sub_dorm))
    assert "dormitory" in dict(extract_not_null_cols(compound_and))

    compound_or = pg.select(Guest).where((Guest.peanut_points > 0) | pg.exists(sub_room))
    assert "room" in dict(extract_not_null_cols(compound_or))

    negated = pg.select(Guest).where(~pg.exists(sub_dorm))
    assert "dormitory" in dict(extract_not_null_cols(negated))

    bool_helpers = pg.select(Guest).where(
        pg.and_(Guest.peanut_points > 0, pg.or_(pg.exists(sub_dorm), pg.exists(sub_room)))
    )
    assert {"dormitory", "room"} <= set(dict(extract_not_null_cols(bool_helpers)))

    scalar_cmp = pg.select(Guest).where(Guest.peanut_points > pg.subquery(sub_scalar))
    assert "room" in dict(extract_not_null_cols(scalar_cmp))

    case_sub = pg.select(Guest).where(
        pg.case((pg.exists(sub_dorm), pg.lit(1)), else_=pg.lit(0)) == 1
    )
    assert "dormitory" in dict(extract_not_null_cols(case_sub))

    upd_sub = pg.update(Guest).set(peanut_points=1).where(pg.exists(sub_dorm))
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
