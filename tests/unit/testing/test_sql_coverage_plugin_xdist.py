"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import json
from pathlib import Path
from typing import Any

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import (
    SqlCoverageReport,
    SqlQueryCoverage,
)
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _DummyWorkerNode,
    _load_plugin_module,
    _make_config,
    _sample_report,
    _set_xdist_attr,
)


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
    blank_payload: Any = r_ack.to_payload()
    assert isinstance(blank_payload["queries"], list)
    blank_payload["queries"][0]["unprobeable_ack_reason"] = "   "
    p_blank.write_text(json.dumps(blank_payload), encoding="utf-8")

    assert (
        combine_main([str(p_ack), str(p_unack), "--fail-under", "0", "--fail-on-unprobeable"]) == 1
    )
    with pytest.raises(ValueError, match="unprobeable_ack_reason"):
        combine_sql_coverage([p_blank], fail_under=0.0, fail_on_unprobeable=True)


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
