"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import json
from pathlib import Path
from typing import Any

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import SqlCoverageReport
from tests.unit.runtime._sql_cov_helpers import make_payload, make_query
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _make_config,
    _sample_report,
    _set_xdist_attr,
)
from tests.unit.testing._sql_cov_helpers import load_plugin, run_plugin_session


def test_plugin_xdist_worker_and_controller_merge(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = load_plugin(request.config)

    # Worker node serializes payload into config.workeroutput; suppresses terminal output.
    worker_cfg = _make_config(plugin, ["--pgdorm-sql-cov", "--pgdorm-sql-cov-fail-under=90"])
    worker_output: dict[str, object] = {}
    _set_xdist_attr(worker_cfg, "workerinput", {"workerid": "gw0"})
    _set_xdist_attr(worker_cfg, "workeroutput", worker_output)
    plugin.pytest_configure(worker_cfg)
    w_sess = _DummySession(worker_cfg)
    plugin.pytest_sessionfinish(w_sess)
    w_rep = _DummyTerminalReporter()
    plugin.pytest_terminal_summary(w_rep, worker_cfg)
    plugin.pytest_unconfigure(worker_cfg)
    assert w_sess.exitstatus == pytest.ExitCode.OK
    assert "pgdorm_sql_cov" in worker_output
    assert w_rep.lines == []

    # Worker without a dict workeroutput is handled defensively.
    worker_no_out = _make_config(plugin, ["--pgdorm-sql-cov"])
    _set_xdist_attr(worker_no_out, "workerinput", {"workerid": "gw1"})
    plugin.pytest_configure(worker_no_out)
    plugin.pytest_sessionfinish(_DummySession(worker_no_out))
    plugin.pytest_unconfigure(worker_no_out)

    # Controller merges two complementary worker payloads -> 100%, writes all 5 formats.
    out = tmp_path / "nested"
    outs = {
        "json": out / "sql-cov.json",
        "lcov": out / "sql-cov.lcov",
        "cobertura": out / "sql-cov.xml",
        "codequality": out / "gl-sql-cov.json",
        "probes": out / "sql-probes.sql",
    }
    r0 = _sample_report(hit_mask=0b01, hit_counts=(1, 0))
    r1 = _sample_report(hit_mask=0b10, hit_counts=(0, 2))
    ctrl_args = [
        "--pgdorm-sql-cov-source=pgdorm",
        "--pgdorm-sql-cov-source=app",
        "--pgdorm-sql-cov-fail-under=100",
        "--pgdorm-sql-cov-fail-on-probe-error",
        f"--pgdorm-sql-cov-base-dir={tmp_path}",
        "--pgdorm-sql-cov-report=term",
        *(f"--pgdorm-sql-cov-report={k}:{p}" for k, p in outs.items()),
    ]
    rc_ctrl, ctrl_rep = run_plugin_session(
        plugin,
        ctrl_args,
        [
            ("gw0", {"pgdorm_sql_cov": r0.to_payload()}, None),
            ("gw1", {"pgdorm_sql_cov": r1.to_payload()}, None),
            ("gw3", {}, None),
        ],
    )
    assert rc_ctrl == pytest.ExitCode.OK
    assert all(p.is_file() for p in outs.values())
    assert "pgdorm SQL Branch Coverage Probes" in outs["probes"].read_text(encoding="utf-8")
    assert "SF:app/queries.py" in outs["lcov"].read_text(encoding="utf-8")
    assert "coverage-04.dtd" in outs["cobertura"].read_text(encoding="utf-8")
    assert json.loads(outs["codequality"].read_text(encoding="utf-8")) == []
    merged = SqlCoverageReport.from_payload(json.loads(outs["json"].read_text(encoding="utf-8")))
    assert (merged.covered_branches, merged.total_branches, merged.coverage_pct) == (2, 2, 100.0)
    assert ctrl_rep.sections == ["-:pgdorm SQL branch coverage"]

    # Crashed worker fails even when surviving workers hit 100%.
    rc_crash, crash_rep = run_plugin_session(
        plugin,
        [
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=100",
            "--pgdorm-sql-cov-report=term-missing",
        ],
        [("gw0", {"pgdorm_sql_cov": merged.to_payload()}, None), ("gw2", {}, "worker terminated")],
    )
    assert rc_crash == pytest.ExitCode.TESTS_FAILED
    assert any("incomplete xdist SQL coverage worker" in ln for ln, _ in crash_rep.lines)
    assert any("Incomplete xdist SQL coverage workers" in ln for ln, _ in crash_rep.lines)

    # --pgdorm-sql-cov-fail-on-probe-error fails on probe_error_queries.
    err_rep = SqlCoverageReport(
        queries=(
            make_query(
                "err0000000000001",
                branches=r0.queries[0].branches,
                hit_mask=0b11,
                probe_errors=("statement timeout",),
            ),
        )
    )
    rc_err, _ = run_plugin_session(
        plugin,
        ["--pgdorm-sql-cov-fail-on-probe-error"],
        [("gw0", {"pgdorm_sql_cov": err_rep.to_payload()}, None)],
    )
    assert rc_err == pytest.ExitCode.TESTS_FAILED

    # Partial merged coverage below fail-under fails; json-only skips term section.
    rc_fail, fail_rep = run_plugin_session(
        plugin,
        [
            "--pgdorm-sql-cov-fail-under=90",
            f"--pgdorm-sql-cov-report=json:{tmp_path / 'partial.json'}",
        ],
        [("gw0", {"pgdorm_sql_cov": r0.to_payload()}, None)],
    )
    assert rc_fail == pytest.ExitCode.TESTS_FAILED
    assert fail_rep.sections == []
    assert any("below --pgdorm-sql-cov-fail-under=90.0%" in ln for ln, _ in fail_rep.lines)


def test_plugin_xdist_fail_closed_on_crashed_malformed_and_partial_ack_workers(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = load_plugin(request.config)
    full = _sample_report(hit_mask=0b11, hit_counts=(1, 1))
    rc_crash, _ = run_plugin_session(
        plugin,
        ["--pgdorm-sql-cov", "--pgdorm-sql-cov-fail-under=100"],
        [("gw0", {"pgdorm_sql_cov": full.to_payload()}, "worker terminated after partial output")],
    )
    assert rc_crash == pytest.ExitCode.TESTS_FAILED

    blank_entry = make_payload(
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
    )
    for bad_payload, frag in (
        ("not-a-mapping", "malformed SQL coverage payload"),
        ({"schema_version": 999, "queries": []}, "invalid SQL coverage payload"),
        (blank_entry, "invalid SQL coverage payload"),
    ):
        rc_bad, rep_bad = run_plugin_session(
            plugin,
            ["--pgdorm-sql-cov-fail-on-unprobeable"],
            [("gw1", {"pgdorm_sql_cov": bad_payload}, None)],
        )
        assert rc_bad == pytest.ExitCode.TESTS_FAILED
        assert any(frag in ln for ln, _ in rep_bad.lines)

    r_ack = SqlCoverageReport(
        queries=(
            make_query(
                "shared0000000001",
                "SELECT random()",
                unprobeable_reason="volatile_function:random",
                unprobeable_ack_reason="acknowledged on worker 0",
            ),
        )
    )
    r_unack = SqlCoverageReport(
        queries=(
            make_query(
                "shared0000000001", "SELECT random()", unprobeable_reason="volatile_function:random"
            ),
        )
    )
    for first, second in ((r_ack, r_unack), (r_unack, r_ack)):
        rc_mix, _ = run_plugin_session(
            plugin,
            ["--pgdorm-sql-cov-fail-on-unprobeable"],
            [
                ("gw0", {"pgdorm_sql_cov": first.to_payload()}, None),
                ("gw1", {"pgdorm_sql_cov": second.to_payload()}, None),
            ],
        )
        assert rc_mix == pytest.ExitCode.TESTS_FAILED

    p_ack, p_unack, p_blank = (
        tmp_path / "mix_ack.json",
        tmp_path / "mix_unack.json",
        tmp_path / "blank_ack.json",
    )
    p_ack.write_text(r_ack.to_json(), encoding="utf-8")
    p_unack.write_text(r_unack.to_json(), encoding="utf-8")
    blank_payload: Any = r_ack.to_payload()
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
    plugin = load_plugin(request.config)
    base = _sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0]
    stale_q = make_query(
        base.shape_hash,
        base.sql,
        callsites=base.callsites,
        branches=base.branches,
        hit_mask=base.hit_mask,
        hit_counts=base.hit_counts,
        unprobeable_ack_reason="legacy reason",
    )
    stale_report = SqlCoverageReport(queries=(stale_q,))
    assert len(stale_report.stale_unprobeable_acks) == 1
    stale_findings = [
        i
        for i in json.loads(stale_report.to_codequality(base_dir=tmp_path))
        if i["check_name"] == "pgdorm.sql_coverage.stale_unprobeable_ack"
    ]
    assert len(stale_findings) == 1
    assert stale_findings[0]["severity"] == "minor"
    assert "legacy reason" in stale_findings[0]["description"]

    rc, _ = run_plugin_session(
        plugin,
        ["--pgdorm-sql-cov-fail-on-stale-ack"],
        [("gw0", {"pgdorm_sql_cov": stale_report.to_payload()}, None)],
    )
    assert rc == pytest.ExitCode.TESTS_FAILED

    stale_json = tmp_path / "stale.json"
    stale_json.write_text(stale_report.to_json(), encoding="utf-8")
    _, _, fail_msg = combine_sql_coverage([stale_json], fail_under=100.0, fail_on_stale_ack=True)
    assert fail_msg is not None
    assert "--fail-on-stale-ack" in fail_msg
    assert combine_main([str(stale_json), "--fail-under", "100", "--fail-on-stale-ack"]) == 1
    assert combine_main([str(stale_json), "--fail-under", "100"]) == 0
