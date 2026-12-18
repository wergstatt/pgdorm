"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import importlib
import json
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol, cast

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    normalize_sql_for_docs,
    sql_coverage,
)
from pgdorm.typing import SqlReportTargets


class _FixtureProto(Protocol):
    def __wrapped__(self) -> Iterator[SqlCoverageRecorder]: ...


class _PluginProto(Protocol):
    sql_cov: _FixtureProto

    def pytest_addoption(self, parser: pytest.Parser) -> None: ...
    def pytest_configure(self, config: pytest.Config) -> None: ...
    def pytest_testnodedown(self, node: object, error: object) -> None: ...
    def pytest_sessionfinish(self, session: object) -> None: ...
    def pytest_terminal_summary(self, terminalreporter: object, config: pytest.Config) -> None: ...
    def pytest_unconfigure(self, config: pytest.Config) -> None: ...


def _load_plugin_module(_config: pytest.Config) -> _PluginProto:
    return cast(_PluginProto, importlib.import_module("pgdorm.testing._pytest_plugin"))


class _OptionGroupStub:
    def __init__(self, parser: _ParserStub) -> None:
        self._parser = parser

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._parser.addoption(*opts, **kwargs)


class _ParserStub:
    def __init__(self) -> None:
        self._ap = __import__("argparse").ArgumentParser(add_help=False)

    def getgroup(self, _name: str, _description: str = "") -> _OptionGroupStub:
        return _OptionGroupStub(self)

    def addoption(self, *opts: str, **kwargs: Any) -> None:
        self._ap.add_argument(*opts, **kwargs)

    def parse(self, args: list[str]) -> object:
        ns, _ = self._ap.parse_known_args(args)
        return ns


def _make_config(plugin: _PluginProto, args: list[str]) -> pytest.Config:
    cfg = pytest.Config.fromdictargs({}, args)
    parser = _ParserStub()
    plugin.pytest_addoption(cast(pytest.Parser, parser))
    ns = parser.parse(args)
    for key, val in vars(ns).items():
        setattr(cfg.option, key, val)
    return cfg


def _sample_report(*, hit_mask: int, hit_counts: tuple[int, int]) -> SqlCoverageReport:
    branches = (
        SqlBranch(
            branch_id="b0",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="true",
            sql_fragment="active = $1",
            description="WHERE predicate true",
        ),
        SqlBranch(
            branch_id="b1",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="false",
            sql_fragment="active = $1",
            description="WHERE predicate false",
        ),
    )
    query = SqlQueryCoverage(
        shape_hash="0123456789abcdef",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.active_guests",
        callsites=(SqlCallsite(file="app/queries.py", line=12, function="load_active"),),
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=1,
    )
    return SqlCoverageReport(queries=(query,))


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


def test_testing_import_does_not_load_pytest() -> None:
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pgdorm.testing; assert 'pytest' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_sql_coverage_context_manager_and_exports() -> None:
    assert SqlBranchKind.WHERE_PREDICATE.value == "where_predicate"
    with sql_coverage(sources=("pgdorm",), include_internal=True) as cov:
        assert isinstance(cov, SqlCoverageRecorder)
        report = cov.report()
        assert isinstance(report, SqlCoverageReport)
        assert report.total_branches == 0


def test_plugin_cli_validation_errors(request: pytest.FixtureRequest) -> None:
    plugin = _load_plugin_module(request.config)
    for bad_args in (
        ["--pgdorm-sql-cov-fail-under=-1"],
        ["--pgdorm-sql-cov-fail-under=101"],
        ["--pgdorm-sql-cov-fail-under=nan"],
        ["--pgdorm-sql-cov-report=html"],
        ["--pgdorm-sql-cov-report=json:"],
        ["--pgdorm-sql-cov-report=lcov:"],
        ["--pgdorm-sql-cov-report=cobertura:"],
        ["--pgdorm-sql-cov-report=codequality:"],
        ["--pgdorm-sql-cov-report=probes:"],
    ):
        cfg = _make_config(plugin, bad_args)
        with pytest.raises(pytest.UsageError):
            plugin.pytest_configure(cfg)


def test_plugin_disabled_is_noop(request: pytest.FixtureRequest) -> None:
    plugin = _load_plugin_module(request.config)
    cfg = _make_config(plugin, [])
    plugin.pytest_configure(cfg)
    plugin.pytest_testnodedown(_DummyWorkerNode(cfg), None)
    plugin.pytest_testnodedown(_DummyWorkerNode("not-a-config"), None)
    session = _DummySession(cfg)
    plugin.pytest_sessionfinish(session)
    reporter = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(reporter, cfg)
    plugin.pytest_unconfigure(cfg)
    assert session.exitstatus == pytest.ExitCode.OK
    assert reporter.sections == []
    assert reporter.lines == []


def test_plugin_fail_under_zero_branches_guard(request: pytest.FixtureRequest) -> None:
    plugin = _load_plugin_module(request.config)

    cfg_fail = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=80"])
    plugin.pytest_configure(cfg_fail)
    session = _DummySession(cfg_fail, exitstatus=pytest.ExitCode.OK)
    plugin.pytest_sessionfinish(session)
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    reporter = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(reporter, cfg_fail)
    assert any("0 coverable SQL branches" in line for line, _ in reporter.lines)
    plugin.pytest_unconfigure(cfg_fail)

    # Threshold 0.0 allows 0/0 cleanly.
    cfg_zero = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=0"])
    plugin.pytest_configure(cfg_zero)
    session_zero = _DummySession(cfg_zero, exitstatus=pytest.ExitCode.OK)
    plugin.pytest_sessionfinish(session_zero)
    assert session_zero.exitstatus == pytest.ExitCode.OK
    plugin.pytest_unconfigure(cfg_zero)

    # Interrupted exit status is preserved even when fail-under fails.
    cfg_int = _make_config(plugin, ["--pgdorm-sql-cov-fail-under=50"])
    plugin.pytest_configure(cfg_int)
    session_int = _DummySession(cfg_int, exitstatus=pytest.ExitCode.INTERRUPTED)
    plugin.pytest_sessionfinish(session_int)
    assert session_int.exitstatus == pytest.ExitCode.INTERRUPTED
    plugin.pytest_unconfigure(cfg_int)


def _set_xdist_attr(cfg: pytest.Config, attr: str, value: object) -> None:
    setattr(cfg, attr, value)


def test_plugin_xdist_worker_and_controller_merge(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = _load_plugin_module(request.config)

    # 1. Worker node serializes payload into config.workeroutput and suppresses terminal output.
    worker_cfg = _make_config(plugin, ["--pgdorm-sql-cov", "--pgdorm-sql-cov-fail-under=90"])
    worker_output: dict[str, object] = {}
    _set_xdist_attr(worker_cfg, "workerinput", {"workerid": "gw0"})
    _set_xdist_attr(worker_cfg, "workeroutput", worker_output)
    plugin.pytest_configure(worker_cfg)
    worker_session = _DummySession(worker_cfg)
    plugin.pytest_sessionfinish(worker_session)
    assert worker_session.exitstatus == pytest.ExitCode.OK
    assert "pgdorm_sql_cov" in worker_output
    worker_rep = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(worker_rep, worker_cfg)
    assert worker_rep.lines == []
    plugin.pytest_unconfigure(worker_cfg)

    # Worker without a dict workeroutput is handled defensively.
    worker_no_out = _make_config(plugin, ["--pgdorm-sql-cov"])
    _set_xdist_attr(worker_no_out, "workerinput", {"workerid": "gw1"})
    plugin.pytest_configure(worker_no_out)
    plugin.pytest_sessionfinish(_DummySession(worker_no_out))
    plugin.pytest_unconfigure(worker_no_out)

    # 2. Controller merges two complementary worker payloads -> 100%, writes all 5 formats.
    out_json = tmp_path / "nested" / "sql-cov.json"
    out_lcov = tmp_path / "nested" / "sql-cov.lcov"
    out_cob = tmp_path / "nested" / "sql-cov.xml"
    out_cq = tmp_path / "nested" / "gl-sql-cov.json"
    out_probes = tmp_path / "nested" / "sql-probes.sql"
    ctrl_cfg = _make_config(
        plugin,
        [
            "--pgdorm-sql-cov-source=pgdorm",
            "--pgdorm-sql-cov-source=app",
            "--pgdorm-sql-cov-fail-under=100",
            "--pgdorm-sql-cov-fail-on-probe-error",
            f"--pgdorm-sql-cov-base-dir={tmp_path}",
            "--pgdorm-sql-cov-report=term",
            f"--pgdorm-sql-cov-report=json:{out_json}",
            f"--pgdorm-sql-cov-report=lcov:{out_lcov}",
            f"--pgdorm-sql-cov-report=cobertura:{out_cob}",
            f"--pgdorm-sql-cov-report=codequality:{out_cq}",
            f"--pgdorm-sql-cov-report=probes:{out_probes}",
        ],
    )
    plugin.pytest_configure(ctrl_cfg)
    r0 = _sample_report(hit_mask=0b01, hit_counts=(1, 0))
    r1 = _sample_report(hit_mask=0b10, hit_counts=(0, 2))
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            ctrl_cfg, workeroutput={"pgdorm_sql_cov": r0.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            ctrl_cfg, workeroutput={"pgdorm_sql_cov": r1.to_payload()}, worker_id="gw1"
        ),
        None,
    )
    plugin.pytest_testnodedown(
        _DummyWorkerNode(ctrl_cfg, workeroutput={}, worker_id="gw3"),
        None,
    )
    ctrl_session = _DummySession(ctrl_cfg)
    plugin.pytest_sessionfinish(ctrl_session)
    assert ctrl_session.exitstatus == pytest.ExitCode.OK
    assert out_json.is_file()
    assert out_lcov.is_file()
    assert out_cob.is_file()
    assert out_cq.is_file()
    assert out_probes.is_file()
    assert "pgdorm SQL Branch Coverage Probes" in out_probes.read_text(encoding="utf-8")
    assert "SF:app/queries.py" in out_lcov.read_text(encoding="utf-8")
    assert "coverage-04.dtd" in out_cob.read_text(encoding="utf-8")
    assert json.loads(out_cq.read_text(encoding="utf-8")) == []
    written = json.loads(out_json.read_text(encoding="utf-8"))
    merged = SqlCoverageReport.from_payload(written)
    assert merged.covered_branches == 2
    assert merged.total_branches == 2
    assert merged.coverage_pct == 100.0

    ctrl_rep = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(ctrl_rep, ctrl_cfg)
    assert ctrl_rep.sections == ["-:pgdorm SQL branch coverage"]
    plugin.pytest_unconfigure(ctrl_cfg)

    # 2b. Crashed xdist worker fails the session even when surviving workers hit 100%.
    crash_cfg = _make_config(
        plugin,
        [
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=100",
            "--pgdorm-sql-cov-report=term-missing",
        ],
    )
    plugin.pytest_configure(crash_cfg)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            crash_cfg, workeroutput={"pgdorm_sql_cov": merged.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    plugin.pytest_testnodedown(
        _DummyWorkerNode(crash_cfg, workeroutput={}, worker_id="gw2"),
        "worker terminated",
    )
    crash_session = _DummySession(crash_cfg)
    plugin.pytest_sessionfinish(crash_session)
    assert crash_session.exitstatus == pytest.ExitCode.TESTS_FAILED
    crash_rep = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(crash_rep, crash_cfg)
    assert any("incomplete xdist SQL coverage worker" in ln for ln, _ in crash_rep.lines)
    assert any("Incomplete xdist SQL coverage workers" in ln for ln, _ in crash_rep.lines)
    plugin.pytest_unconfigure(crash_cfg)

    # 2c. --pgdorm-sql-cov-fail-on-probe-error fails on probe_error_queries.
    err_report = SqlCoverageReport(
        queries=(
            SqlQueryCoverage(
                shape_hash="err0000000000001",
                sql="SELECT 1",
                branches=r0.queries[0].branches,
                hit_mask=0b11,
                hit_counts=(1, 1),
                executions=1,
                probe_errors=("statement timeout",),
            ),
        )
    )
    err_cfg = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-probe-error"])
    plugin.pytest_configure(err_cfg)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            err_cfg, workeroutput={"pgdorm_sql_cov": err_report.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    err_session = _DummySession(err_cfg)
    plugin.pytest_sessionfinish(err_session)
    assert err_session.exitstatus == pytest.ExitCode.TESTS_FAILED
    plugin.pytest_unconfigure(err_cfg)

    # 3. Partial merged coverage below fail-under fails and json-only skips term section.
    json_only = tmp_path / "partial.json"
    fail_cfg = _make_config(
        plugin,
        [
            "--pgdorm-sql-cov-fail-under=90",
            f"--pgdorm-sql-cov-report=json:{json_only}",
        ],
    )
    plugin.pytest_configure(fail_cfg)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            fail_cfg, workeroutput={"pgdorm_sql_cov": r0.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    fail_session = _DummySession(fail_cfg)
    plugin.pytest_sessionfinish(fail_session)
    assert fail_session.exitstatus == pytest.ExitCode.TESTS_FAILED
    fail_rep = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(fail_rep, fail_cfg)
    assert fail_rep.sections == []
    assert any("below --pgdorm-sql-cov-fail-under=90.0%" in ln for ln, _ in fail_rep.lines)
    plugin.pytest_unconfigure(fail_cfg)


def test_sql_cov_fixture_yields_recorder(request: pytest.FixtureRequest) -> None:
    plugin = _load_plugin_module(request.config)
    gen = plugin.sql_cov.__wrapped__()
    rec = next(gen)
    assert isinstance(rec, SqlCoverageRecorder)
    assert rec.report().total_branches == 0
    with pytest.raises(StopIteration):
        next(gen)


def test_sql_cov_combine_cli_and_floor_enforcement(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="At least one"):
        combine_sql_coverage([])

    p0 = tmp_path / "part0.json"
    p1 = tmp_path / "part1.json"
    empty_p = tmp_path / "empty.json"
    err_p = tmp_path / "probe_err.json"
    out_p = tmp_path / "combined" / "merged.json"
    out_lcov = tmp_path / "combined" / "merged.lcov"
    out_cob = tmp_path / "combined" / "merged.xml"
    out_cq = tmp_path / "combined" / "merged-cq.json"
    out_probes = tmp_path / "combined" / "merged-probes.sql"
    p0.write_text(_sample_report(hit_mask=0b01, hit_counts=(1, 0)).to_json(), encoding="utf-8")
    p1.write_text(_sample_report(hit_mask=0b10, hit_counts=(0, 1)).to_json(), encoding="utf-8")
    empty_p.write_text(SqlCoverageReport().to_json(), encoding="utf-8")
    err_q = SqlQueryCoverage(
        shape_hash="err9999999999999",
        sql="SELECT 1",
        branches=_sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0].branches,
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
        probe_errors=("probe crash",),
    )
    err_p.write_text(SqlCoverageReport(queries=(err_q,)).to_json(), encoding="utf-8")

    rc_ok = combine_main(
        [
            str(p0),
            str(p1),
            "--json-out",
            str(out_p),
            "--lcov-out",
            str(out_lcov),
            "--cobertura-out",
            str(out_cob),
            "--codequality-out",
            str(out_cq),
            "--probes-out",
            str(out_probes),
            "--base-dir",
            str(tmp_path),
            "--fail-under",
            "100",
        ]
    )
    assert rc_ok == 0
    assert out_p.is_file()
    assert out_lcov.is_file()
    assert out_cob.is_file()
    assert out_cq.is_file()
    assert out_probes.is_file()
    assert "pgdorm SQL Branch Coverage Probes" in out_probes.read_text(encoding="utf-8")
    assert SqlCoverageReport.from_json(out_p.read_text(encoding="utf-8")).coverage_pct == 100.0

    rc_fail_partial = combine_main([str(p0), "--fail-under", "80", "--no-show-missing"])
    assert rc_fail_partial == 1

    rc_fail_empty = combine_main([str(empty_p), "--fail-under", "10"])
    assert rc_fail_empty == 1

    # Default --fail-on-probe-error fails even at 100% coverage; --no-fail-on-probe-error passes.
    assert combine_main([str(err_p), "--fail-under", "100"]) == 1
    assert combine_main([str(err_p), "--fail-under", "100", "--no-fail-on-probe-error"]) == 0


def test_fail_on_unprobeable_plugin_and_combine_cli(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = _load_plugin_module(request.config)
    q_unack = SqlQueryCoverage(
        shape_hash="unack00000000001",
        sql="SELECT random()",
        executions=1,
        unprobeable_reason="volatile_function:random",
    )
    q_ack = SqlQueryCoverage(
        shape_hash="ack0000000000001",
        sql="SELECT uuidv7()",
        executions=1,
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="health check",
    )
    q_stale = SqlQueryCoverage(
        shape_hash="stale00000000001",
        sql="SELECT 1",
        branches=_sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0].branches,
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
        unprobeable_ack_reason="now probeable",
    )

    rep_unack = SqlCoverageReport(queries=(q_unack, q_stale))
    rep_ack = SqlCoverageReport(queries=(q_ack, q_stale))

    # Plugin: --pgdorm-sql-cov-fail-on-unprobeable auto-enables, fails on unack, passes on ack/stale
    cfg_fail = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-unprobeable"])
    plugin.pytest_configure(cfg_fail)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            cfg_fail, workeroutput={"pgdorm_sql_cov": rep_unack.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    sess_fail = _DummySession(cfg_fail)
    plugin.pytest_sessionfinish(sess_fail)
    assert sess_fail.exitstatus == pytest.ExitCode.TESTS_FAILED
    term_fail = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(term_fail, cfg_fail)
    assert any("--pgdorm-sql-cov-fail-on-unprobeable" in ln for ln, _ in term_fail.lines)
    plugin.pytest_unconfigure(cfg_fail)

    cfg_ok = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-unprobeable"])
    plugin.pytest_configure(cfg_ok)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            cfg_ok, workeroutput={"pgdorm_sql_cov": rep_ack.to_payload()}, worker_id="gw0"
        ),
        None,
    )
    sess_ok = _DummySession(cfg_ok)
    plugin.pytest_sessionfinish(sess_ok)
    assert sess_ok.exitstatus == pytest.ExitCode.OK
    plugin.pytest_unconfigure(cfg_ok)

    # tools/sql_cov_combine.py --fail-on-unprobeable
    p_unack = tmp_path / "unack.json"
    p_ack = tmp_path / "ack.json"
    p_unack.write_text(rep_unack.to_json(), encoding="utf-8")
    p_ack.write_text(rep_ack.to_json(), encoding="utf-8")

    assert combine_main([str(p_unack), "--fail-under", "100"]) == 0
    assert combine_main([str(p_unack), "--fail-under", "100", "--fail-on-unprobeable"]) == 1
    assert combine_main([str(p_ack), "--fail-under", "100", "--fail-on-unprobeable"]) == 0
    _, _, fail_msg = combine_sql_coverage([p_unack], fail_under=100.0, fail_on_unprobeable=True)
    assert fail_msg is not None
    assert "--fail-on-unprobeable" in fail_msg


def test_pytest11_shim_does_not_import_pgdorm_eagerly() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, _pgdorm_pytest; assert 'pgdorm' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_plugin_xdist_fail_closed_on_crashed_malformed_and_partial_ack_workers(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = _load_plugin_module(request.config)
    full = _sample_report(hit_mask=0b11, hit_counts=(1, 1))

    # 1. Crashed worker that still has a payload in workeroutput MUST fail closed.
    cfg_crash = _make_config(plugin, ["--pgdorm-sql-cov", "--pgdorm-sql-cov-fail-under=100"])
    plugin.pytest_configure(cfg_crash)
    plugin.pytest_testnodedown(
        _DummyWorkerNode(
            cfg_crash, workeroutput={"pgdorm_sql_cov": full.to_payload()}, worker_id="gw0"
        ),
        "worker terminated after partial output",
    )
    sess_crash = _DummySession(cfg_crash)
    plugin.pytest_sessionfinish(sess_crash)
    assert sess_crash.exitstatus == pytest.ExitCode.TESTS_FAILED
    plugin.pytest_unconfigure(cfg_crash)

    # 2. Malformed (non-mapping) or invalid payload with error=None MUST fail closed.
    for bad_payload, expected_fragment in (
        ("not-a-mapping", "malformed SQL coverage payload"),
        ({"schema_version": 999, "queries": []}, "invalid SQL coverage payload"),
        (
            {
                "schema_version": 1,
                "queries": [
                    {
                        "shape_hash": "blank00000000001",
                        "sql": "SELECT random()",
                        "op_tag": None,
                        "callsites": [],
                        "branches": [],
                        "hit_mask_hex": "0",
                        "hit_counts": [],
                        "executions": 1,
                        "unprobeable_reason": "volatile_function:random",
                        "unprobeable_ack_reason": "   ",
                        "probe_errors": [],
                    }
                ],
            },
            "invalid SQL coverage payload",
        ),
    ):
        cfg_bad = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-unprobeable"])
        plugin.pytest_configure(cfg_bad)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_bad, workeroutput={"pgdorm_sql_cov": bad_payload}, worker_id="gw1"
            ),
            None,
        )
        sess_bad = _DummySession(cfg_bad)
        plugin.pytest_sessionfinish(sess_bad)
        assert sess_bad.exitstatus == pytest.ExitCode.TESTS_FAILED
        rep_bad = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(rep_bad, cfg_bad)
        assert any(expected_fragment in ln for ln, _ in rep_bad.lines)
        plugin.pytest_unconfigure(cfg_bad)

    # 3. Cross-worker ack + unack merge fails closed in BOTH completion orders.
    q_ack = SqlQueryCoverage(
        shape_hash="shared0000000001",
        sql="SELECT random()",
        executions=1,
        unprobeable_reason="volatile_function:random",
        unprobeable_ack_reason="acknowledged on worker 0",
    )
    q_unack = SqlQueryCoverage(
        shape_hash="shared0000000001",
        sql="SELECT random()",
        executions=1,
        unprobeable_reason="volatile_function:random",
        unprobeable_ack_reason=None,
    )
    r_ack = SqlCoverageReport(queries=(q_ack,))
    r_unack = SqlCoverageReport(queries=(q_unack,))
    for first, second in ((r_ack, r_unack), (r_unack, r_ack)):
        cfg_mix = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-unprobeable"])
        plugin.pytest_configure(cfg_mix)
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_mix, workeroutput={"pgdorm_sql_cov": first.to_payload()}, worker_id="gw0"
            ),
            None,
        )
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg_mix, workeroutput={"pgdorm_sql_cov": second.to_payload()}, worker_id="gw1"
            ),
            None,
        )
        sess_mix = _DummySession(cfg_mix)
        plugin.pytest_sessionfinish(sess_mix)
        assert sess_mix.exitstatus == pytest.ExitCode.TESTS_FAILED
        plugin.pytest_unconfigure(cfg_mix)

    # 4. combine_sql_coverage fails closed on cross-file ack/unack and rejects blank ack JSON.
    p_ack = tmp_path / "mix_ack.json"
    p_unack = tmp_path / "mix_unack.json"
    p_blank = tmp_path / "blank_ack.json"
    p_ack.write_text(r_ack.to_json(), encoding="utf-8")
    p_unack.write_text(r_unack.to_json(), encoding="utf-8")
    blank_payload = r_ack.to_payload()
    assert isinstance(blank_payload["queries"], list)
    blank_payload["queries"][0]["unprobeable_ack_reason"] = "   "
    p_blank.write_text(json.dumps(blank_payload), encoding="utf-8")

    assert (
        combine_main([str(p_ack), str(p_unack), "--fail-under", "0", "--fail-on-unprobeable"]) == 1
    )
    with pytest.raises(ValueError, match="unprobeable_ack_reason"):
        combine_sql_coverage([p_blank], fail_under=0.0, fail_on_unprobeable=True)


def test_to_probes_sql_and_report_targets(tmp_path: Path) -> None:
    q_probed = SqlQueryCoverage(
        shape_hash="aaa1111111111111",
        sql='SELECT "a"\n\nFROM "t"\nWHERE "a" > $1',
        op_tag="items.load",
        branches=(
            SqlBranch(
                branch_id="b0",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="true",
                sql_fragment='"a" > $1',
                description="predicate true",
            ),
            SqlBranch(
                branch_id="b1",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="false",
                sql_fragment='"a" > $1',
                description="predicate false",
            ),
        ),
        hit_mask=0b01,
        hit_counts=(3, 0),
        executions=3,
        probe_sql='SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";',
        probe_timing="pre",
        callsites=(SqlCallsite(file=str(tmp_path / "app.py"), line=42, function="load_items"),),
    )
    q_branchless = SqlQueryCoverage(
        shape_hash="bbb2222222222222",
        sql='SELECT 1 FROM "t"',
        branches=(
            SqlBranch(
                branch_id="r0",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="non_empty",
                sql_fragment="result",
                description="at least one row",
            ),
            SqlBranch(
                branch_id="r1",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="empty",
                sql_fragment="result",
                description="zero rows",
            ),
        ),
        hit_mask=0b11,
        hit_counts=(),
        executions=2,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="ccc3333333333333",
        sql="SELECT clock_timestamp()",
        executions=1,
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    report = SqlCoverageReport(queries=(q_probed, q_branchless, q_unp))
    rendered = report.to_probes_sql(base_dir=tmp_path)
    assert "-- pgdorm SQL Branch Coverage Probes (3/4 branches, 75.0%)" in rendered
    assert "op_tag=items.load" in rendered
    assert "-- callsite: app.py:42 (load_items)" in rendered
    assert "[HIT x3] where_predicate:true" in rendered
    assert "[MISS] where_predicate:false" in rendered
    assert "[HIT x1] where_predicate:non_empty" in rendered
    assert 'SELECT ARRAY[bool_or("a" > $1), bool_or(NOT ("a" > $1))] FROM "t";' in rendered
    assert "-- (no SQL probe: result-derived or branchless)" in rendered
    assert "-- (unprobeable: volatile_function:clock_timestamp)" in rendered
    assert "\n--\n" in rendered

    default_on = SqlReportTargets.parse((), default_term_missing=True)
    assert default_on.show_term is True
    assert default_on.show_missing is True
    assert default_on.needs_probe_sql is False

    default_off = SqlReportTargets.parse((), default_term_missing=False)
    assert default_off.show_term is False
    assert default_off.show_missing is False
    default_off.write_files(report, base_dir=tmp_path)

    full = SqlReportTargets.parse(
        (
            "term-missing",
            f"json:{tmp_path / 'out' / 'cov.json'}",
            f"lcov:{tmp_path / 'out' / 'cov.lcov'}",
            f"cobertura:{tmp_path / 'out' / 'cov.xml'}",
            f"codequality:{tmp_path / 'out' / 'cq.json'}",
            f"probes:{tmp_path / 'out' / 'probes.sql'}",
        ),
        default_term_missing=False,
    )
    assert full.needs_probe_sql is True
    full.write_files(report, base_dir=tmp_path)
    assert (tmp_path / "out" / "probes.sql").is_file()

    with pytest.raises(ValueError, match="non-empty file path"):
        SqlReportTargets.parse(("probes:   ",), default_term_missing=False)
    with pytest.raises(ValueError, match="Invalid SQL coverage report spec"):
        SqlReportTargets.parse(("xml:bad.xml",), default_term_missing=False)


def test_sql_coverage_report_diff_and_formatting(tmp_path: Path) -> None:
    b0 = SqlBranch(
        branch_id="b0",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="true",
        sql_fragment="active = $1",
        description="active true",
    )
    b1 = SqlBranch(
        branch_id="b1",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="false",
        sql_fragment="active = $1",
        description="active false",
    )
    b2 = SqlBranch(
        branch_id="b2",
        kind=SqlBranchKind.WHERE_PREDICATE,
        outcome="unknown",
        sql_fragment="active = $1",
        description="active unknown",
    )
    q_base = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        callsites=(SqlCallsite(file="app/queries.py", line=10, function="list_guests"),),
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(2, 0),
        executions=2,
    )
    q_removed = SqlQueryCoverage(
        shape_hash="2222222222222222",
        sql="SELECT id FROM room WHERE floor > $1",
        branches=(b0, b1),
        hit_mask=0b11,
        hit_counts=(1, 1),
        executions=1,
    )
    baseline = SqlCoverageReport(queries=(q_base, q_removed), root=str(tmp_path))

    # Identical report has 0 delta and no regressions.
    same = baseline.diff(baseline)
    assert same.delta_pct == 0.0
    assert same.has_regressions is False
    assert "SQL Coverage Diff: 75.0% -> 75.0% (+0.0 pp)" in same.format_term(base_dir=tmp_path)

    # Current report: b0 regresses, b1 newly covered, b2 not in baseline (ignored in delta),
    # plus new query, new unprobeable query, and new probe error query.
    q_curr = SqlQueryCoverage(
        shape_hash="1111111111111111",
        sql="SELECT id FROM guest WHERE active = $1",
        op_tag="desk.guests",
        callsites=(),
        branches=(b0, b1, b2),
        hit_mask=0b010,
        hit_counts=(0, 3, 0),
        executions=3,
    )
    q_new = SqlQueryCoverage(
        shape_hash="3333333333333333",
        sql="SELECT code FROM dormitory WHERE country = $1",
        op_tag="desk.dorms",
        branches=(b0, b1),
        hit_mask=0b01,
        hit_counts=(1, 0),
        executions=1,
    )
    q_unp = SqlQueryCoverage(
        shape_hash="4444444444444444",
        sql="SELECT clock_timestamp()",
        executions=1,
        unprobeable_reason="volatile_function:clock_timestamp",
    )
    q_err = SqlQueryCoverage(
        shape_hash="5555555555555555",
        sql="SELECT 1",
        executions=1,
        probe_errors=("syntax error",),
    )
    current = SqlCoverageReport(queries=(q_curr, q_new, q_unp, q_err))
    diff = current.diff(baseline)

    assert diff.has_regressions is True
    assert len(diff.regressed) == 1
    assert diff.regressed[0].branch.branch_id == "b0"
    assert len(diff.newly_covered) == 1
    assert diff.newly_covered[0].branch.branch_id == "b1"
    assert [q.shape_hash for q in diff.new_queries] == [
        "3333333333333333",
        "4444444444444444",
        "5555555555555555",
    ]
    assert [q.shape_hash for q in diff.removed_queries] == ["2222222222222222"]
    assert [q.shape_hash for q in diff.new_unprobeable] == ["4444444444444444"]
    assert [q.shape_hash for q in diff.new_probe_errors] == ["5555555555555555"]

    rendered = diff.format_term(base_dir=tmp_path)
    assert "Regressed branches (1):" in rendered
    assert "Newly covered branches (1):" in rendered
    assert "New queries (3):" in rendered
    assert "Removed queries (1):" in rendered
    assert "New unprobeable queries (1):" in rendered
    assert "New probe errors (1):" in rendered
    assert "app/queries.py:10 (list_guests)" in rendered

    # Test op_tag and shape_hash fallback labels in delta formatting.
    q_no_cs_base = SqlQueryCoverage(
        shape_hash="6666666666666666",
        sql="SELECT 1 WHERE a = $1",
        op_tag="ops.tag",
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )
    q_no_cs_curr = SqlQueryCoverage(
        shape_hash="6666666666666666",
        sql="SELECT 1 WHERE a = $1",
        op_tag="ops.tag",
        branches=(b0,),
        hit_mask=0b0,
        hit_counts=(0,),
        executions=1,
    )
    q_shape_base = SqlQueryCoverage(
        shape_hash="7777777777777777",
        sql="SELECT 2 WHERE a = $1",
        branches=(b0,),
        hit_mask=0b1,
        hit_counts=(1,),
        executions=1,
    )
    q_shape_curr = SqlQueryCoverage(
        shape_hash="7777777777777777",
        sql="SELECT 2 WHERE a = $1",
        branches=(b0,),
        hit_mask=0b0,
        hit_counts=(0,),
        executions=1,
    )
    fallback_diff = SqlCoverageReport(queries=(q_no_cs_curr, q_shape_curr)).diff(
        SqlCoverageReport(queries=(q_no_cs_base, q_shape_base))
    )
    fallback_text = fallback_diff.format_term(base_dir=tmp_path)
    assert "op:ops.tag" in fallback_text
    assert "shape:777777777777" in fallback_text
    parsed_json = json.loads(diff.to_json())
    assert parsed_json["has_regressions"] is True
    assert len(parsed_json["regressed"]) == 1


def test_plugin_baseline_and_fail_on_regression(
    pytestconfig: pytest.Config,
    tmp_path: Path,
) -> None:
    plugin = _load_plugin_module(pytestconfig)

    # --pgdorm-sql-cov-fail-on-regression without --pgdorm-sql-cov-baseline fails fast.
    cfg_missing = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-regression"])
    with pytest.raises(pytest.UsageError, match="requires --pgdorm-sql-cov-baseline"):
        plugin.pytest_configure(cfg_missing)

    # Corrupt or missing baseline file fails fast in pytest_configure.
    cfg_bad = _make_config(plugin, [f"--pgdorm-sql-cov-baseline={tmp_path / 'missing.json'}"])
    with pytest.raises(pytest.UsageError, match="Failed to load --pgdorm-sql-cov-baseline"):
        plugin.pytest_configure(cfg_bad)

    baseline_path = tmp_path / "baseline.json"
    baseline_report = _sample_report(hit_mask=0b11, hit_counts=(1, 1))
    baseline_path.write_text(baseline_report.to_json(), encoding="utf-8")

    # Regression fails session & prints diff section in terminal summary.
    cfg_reg = _make_config(
        plugin,
        [
            f"--pgdorm-sql-cov-baseline={baseline_path}",
            "--pgdorm-sql-cov-fail-on-regression",
        ],
    )
    plugin.pytest_configure(cfg_reg)
    try:
        regressed = _sample_report(hit_mask=0b01, hit_counts=(1, 0))
        q_unp = SqlQueryCoverage(
            shape_hash="9999999999999999",
            sql="SELECT clock_timestamp()",
            executions=1,
            unprobeable_reason="volatile_function:clock_timestamp",
        )
        q_err = SqlQueryCoverage(
            shape_hash="aaaaaaaaaaaaaaaa",
            sql="SELECT 1",
            executions=1,
            probe_errors=("boom",),
        )
        worker_rep = SqlCoverageReport(queries=(*regressed.queries, q_unp, q_err))

        class _Node:
            def __init__(self) -> None:
                self.config = cfg_reg
                self.gateway = type("_GW", (), {"id": "gw0"})()
                self.workeroutput = {"pgdorm_sql_cov": worker_rep.to_payload()}

        plugin.pytest_testnodedown(_Node(), None)
        session = _DummySession(cfg_reg)
        plugin.pytest_sessionfinish(session)
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED

        tr = _DummyTerminalReporter()
        plugin.pytest_terminal_summary(tr, cfg_reg)
        assert "-:pgdorm SQL coverage diff" in tr.sections
        rendered = "\n".join(line for line, _ in tr.lines)
        assert "SQL Coverage Diff:" in rendered
        assert "regressed branch(es)" in rendered
        assert "new unprobeable query(ies)" in rendered
        assert "new probe error(s)" in rendered
        assert "coverage dropped" in rendered
    finally:
        plugin.pytest_unconfigure(cfg_reg)

    # Matching baseline passes cleanly without regressions.
    cfg_ok = _make_config(
        plugin,
        [
            f"--pgdorm-sql-cov-baseline={baseline_path}",
            "--pgdorm-sql-cov-fail-on-regression",
        ],
    )
    plugin.pytest_configure(cfg_ok)
    try:

        class _OkNode:
            def __init__(self) -> None:
                self.config = cfg_ok
                self.gateway = type("_GW", (), {"id": "gw0"})()
                self.workeroutput = {"pgdorm_sql_cov": baseline_report.to_payload()}

        plugin.pytest_testnodedown(_OkNode(), None)
        ok_session = _DummySession(cfg_ok)
        plugin.pytest_sessionfinish(ok_session)
        assert ok_session.exitstatus == pytest.ExitCode.OK
    finally:
        plugin.pytest_unconfigure(cfg_ok)

    # Exercise each individual regression cause branch in _evaluate_regression.
    eval_reg = importlib.import_module("pgdorm.testing._pytest_plugin")._evaluate_regression
    from pgdorm.typing import SqlBranchDelta, SqlCoverageDiff

    b_sample = baseline_report.queries[0].branches[0]
    delta_sample = SqlBranchDelta(
        shape_hash="0123456789abcdef",
        sql="SELECT 1",
        op_tag=None,
        callsites=(),
        branch=b_sample,
    )
    q_sample = baseline_report.queries[0]
    for single_diff in (
        SqlCoverageDiff(
            baseline_pct=50.0,
            current_pct=50.0,
            delta_pct=0.0,
            baseline_covered=1,
            baseline_total=2,
            current_covered=1,
            current_total=2,
            regressed=(delta_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=100.0,
            delta_pct=0.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=2,
            current_total=2,
            new_unprobeable=(q_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=100.0,
            delta_pct=0.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=2,
            current_total=2,
            new_probe_errors=(q_sample,),
        ),
        SqlCoverageDiff(
            baseline_pct=100.0,
            current_pct=75.0,
            delta_pct=-25.0,
            baseline_covered=2,
            baseline_total=2,
            current_covered=3,
            current_total=4,
        ),
    ):
        assert eval_reg(single_diff, fail_on_regression=True) is not None


def test_normalize_sql_for_docs_parameterized_schema_patterns() -> None:
    sql = (
        'SELECT * FROM "t_0123456789ab".guest JOIN "dorm_ro_alpha".room ON true '
        "WHERE schema_name IN ('t_0123456789ab', 'dorm_rw_beta')"
    )
    default_norm = normalize_sql_for_docs(sql)
    assert '"t_0123456789ab".' not in default_norm
    assert "'<schema>'" in default_norm
    assert '"dorm_ro_alpha".room' in default_norm
    assert "'dorm_rw_beta'" in default_norm

    custom_norm = normalize_sql_for_docs(
        sql,
        extra_schema_patterns=("dorm_(?:ro|rw)_[a-z0-9_]+",),
    )
    assert '"dorm_ro_alpha".' not in custom_norm
    assert "JOIN room ON true" in custom_norm
    assert "'dorm_rw_beta'" not in custom_norm
    assert custom_norm.count("'<schema>'") == 2


def test_sql_cov_omit_globs_and_validation(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="bare str"), sql_coverage(omit="*.py"):
        pass

    app_dir = tmp_path / "app"
    gen_dir = app_dir / "generated"
    rec = SqlCoverageRecorder(
        root=tmp_path,
        omit=("app/generated/**", "**/migrations/*.py"),
    )
    assert not rec._matches_callsite(
        SqlCallsite(file=str(gen_dir / "queries.py"), line=10, function="fn")
    )
    assert not rec._matches_callsite(
        SqlCallsite(file=str(app_dir / "migrations" / "v1.py"), line=10, function="fn")
    )
    assert rec._matches_callsite(
        SqlCallsite(file=str(app_dir / "service.py"), line=10, function="fn")
    )


def test_stale_unprobeable_ack_gate_and_codequality(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    plugin = _load_plugin_module(request.config)
    base = _sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0]
    stale_q = SqlQueryCoverage(
        shape_hash=base.shape_hash,
        sql=base.sql,
        callsites=base.callsites,
        branches=base.branches,
        hit_mask=base.hit_mask,
        hit_counts=base.hit_counts,
        executions=1,
        unprobeable_reason=None,
        unprobeable_ack_reason="legacy reason",
    )
    stale_report = SqlCoverageReport(queries=(stale_q,))
    assert len(stale_report.stale_unprobeable_acks) == 1

    cq_items = json.loads(stale_report.to_codequality(base_dir=tmp_path))
    stale_findings = [
        item
        for item in cq_items
        if item["check_name"] == "pgdorm.sql_coverage.stale_unprobeable_ack"
    ]
    assert len(stale_findings) == 1
    assert stale_findings[0]["severity"] == "minor"
    assert "legacy reason" in stale_findings[0]["description"]

    # Pytest plugin --pgdorm-sql-cov-fail-on-stale-ack fails cleanly.
    cfg = _make_config(plugin, ["--pgdorm-sql-cov-fail-on-stale-ack"])
    plugin.pytest_configure(cfg)
    try:
        plugin.pytest_testnodedown(
            _DummyWorkerNode(
                cfg, workeroutput={"pgdorm_sql_cov": stale_report.to_payload()}, worker_id="gw0"
            ),
            None,
        )
        session = _DummySession(cfg)
        plugin.pytest_sessionfinish(session)
        assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    finally:
        plugin.pytest_unconfigure(cfg)

    # tools/sql_cov_combine.py --fail-on-stale-ack fails cleanly.
    stale_json = tmp_path / "stale.json"
    stale_json.write_text(stale_report.to_json(), encoding="utf-8")
    _, _, fail_msg = combine_sql_coverage([stale_json], fail_under=100.0, fail_on_stale_ack=True)
    assert fail_msg is not None
    assert "--fail-on-stale-ack" in fail_msg
    assert combine_main([str(stale_json), "--fail-under", "100", "--fail-on-stale-ack"]) == 1
    assert combine_main([str(stale_json), "--fail-under", "100"]) == 0


def test_sql_cov_fixture_dedup_inheritance_and_marker_overrides(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    plugin = _load_plugin_module(request.config)
    entry_plugin = cast(_PluginProto, importlib.import_module("_pgdorm_pytest"))
    impl_mod = importlib.import_module("pgdorm.testing._pytest_plugin")

    # Entry-point fixture works with 0 args via __wrapped__().
    gen = entry_plugin.sql_cov.__wrapped__()
    rec0 = next(gen)
    assert isinstance(rec0, SqlCoverageRecorder)
    with pytest.raises(StopIteration):
        next(gen)

    # Inherits session config (omit, capture_probe_sql, root, strict, exact_counts)
    # while intentionally NOT inheriting --pgdorm-sql-cov-source.
    probes_out = tmp_path / "probes.sql"
    cfg = _make_config(
        plugin,
        [
            "--pgdorm-sql-cov-source=pgdorm",
            "--pgdorm-sql-cov-omit=**/skip.py",
            "--pgdorm-sql-cov-strict",
            "--pgdorm-sql-cov-exact-counts",
            f"--pgdorm-sql-cov-base-dir={tmp_path}",
            f"--pgdorm-sql-cov-report=probes:{probes_out}",
        ],
    )
    plugin.pytest_configure(cfg)
    try:

        class _Marker:
            def __init__(self, kwargs: Mapping[str, object]) -> None:
                self.kwargs = kwargs

        class _Node:
            def __init__(self, marker: _Marker | None) -> None:
                self._marker = marker

            def get_closest_marker(self, name: str) -> _Marker | None:
                return self._marker if name == "sql_cov" else None

        class _Req:
            def __init__(self, marker: _Marker | None = None) -> None:
                self.config = cfg
                self.node = _Node(marker)

        def _req(marker: _Marker | None = None) -> pytest.FixtureRequest:
            return cast(pytest.FixtureRequest, _Req(marker))

        inherited = impl_mod.make_sql_cov_recorder(_req())
        assert inherited._source_roots == ()
        assert inherited._omit == ("**/skip.py",)
        assert inherited._capture_probe_sql is True
        assert inherited._root == str(tmp_path.resolve())
        assert inherited._strict is True
        assert inherited._exact_counts is True

        overridden = impl_mod.make_sql_cov_recorder(
            _req(
                _Marker(
                    {
                        "sources": "pgdorm",
                        "omit": ("*.tmp",),
                        "capture_probe_sql": False,
                        "root": tmp_path / "sub",
                        "strict": False,
                        "exact_counts": False,
                        "include_internal": True,
                        "include_unexecuted_prepared": True,
                    }
                )
            )
        )
        assert len(overridden._source_roots) >= 1
        assert overridden._omit == ("*.tmp",)
        assert overridden._capture_probe_sql is False
        assert overridden._strict is False
        assert overridden._exact_counts is False
        assert overridden._include_internal is True
        assert overridden._include_unexecuted_prepared is True

        for bad_kw in ({"unknown": True}, {"sources": 123}, {"root": 123}):
            with pytest.raises(pytest.UsageError):
                impl_mod.make_sql_cov_recorder(_req(_Marker(bad_kw)))

        # Marker without explicit root= preserves inherited root.
        partial = impl_mod.make_sql_cov_recorder(_req(_Marker({"strict": False})))
        assert partial._root == str(tmp_path.resolve())
        assert partial._strict is False
    finally:
        plugin.pytest_unconfigure(cfg)

    # Unconfigured session (state is None) builds clean default recorder.
    plain_cfg = _make_config(plugin, [])

    class _PlainNode:
        def get_closest_marker(self, _name: str) -> None:
            return None

    class _PlainReq:
        config = plain_cfg
        node = _PlainNode()

    plain_rec = impl_mod.make_sql_cov_recorder(cast(pytest.FixtureRequest, _PlainReq()))
    assert plain_rec._strict is False
    assert plain_rec._omit == ()
