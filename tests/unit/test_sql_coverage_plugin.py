"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import importlib
import json
import subprocess
import sys
from collections.abc import Iterator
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
    sql_coverage,
)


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

    # 2. Controller merges two complementary worker payloads -> 100%, writes all 4 formats.
    out_json = tmp_path / "nested" / "sql-cov.json"
    out_lcov = tmp_path / "nested" / "sql-cov.lcov"
    out_cob = tmp_path / "nested" / "sql-cov.xml"
    out_cq = tmp_path / "nested" / "gl-sql-cov.json"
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
