"""Unit tests for the `pgdorm.testing` SQL branch coverage plugin and combine helper."""

import importlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from tools.sql_cov_combine import combine_sql_coverage
from tools.sql_cov_combine import main as combine_main

from pgdorm.testing import (
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    normalize_sql_for_docs,
    sql_coverage,
)
from tests.unit.testing._plugin_helpers import (
    _DummySession,
    _DummyTerminalReporter,
    _DummyWorkerNode,
    _load_plugin_module,
    _make_config,
    _PluginProto,
    _sample_report,
)


def test_sql_coverage_context_manager_and_exports() -> None:
    assert SqlBranchKind.WHERE_PREDICATE.value == "where_predicate"
    with sql_coverage(SqlCoverageConfig(sources=("pgdorm",), include_internal=True)) as cov:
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
    with pytest.raises(TypeError, match="bare str"), sql_coverage(SqlCoverageConfig(omit="*.py")):
        pass

    app_dir = tmp_path / "app"
    gen_dir = app_dir / "generated"
    rec = SqlCoverageRecorder(
        SqlCoverageConfig(
            root=tmp_path,
            omit=("app/generated/**", "**/migrations/*.py"),
        )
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

    # _evaluate_floor_gate enforces fail_under even when total_branches == 1
    from types import SimpleNamespace

    from pgdorm.runtime import SqlBranch

    one_branch_report = SqlCoverageReport(
        root="",
        queries=(
            SqlQueryCoverage(
                shape_hash="h1",
                sql="SELECT 1",
                branches=(
                    SqlBranch(
                        branch_id="b0",
                        kind=SqlBranchKind.WHERE_PREDICATE,
                        outcome="true",
                        sql_fragment="x > 0",
                        description="x > 0 is true",
                    ),
                ),
                hit_mask=0,
            ),
        ),
    )
    floor_msg = impl_mod._evaluate_floor_gate(
        cast(Any, SimpleNamespace(fail_under=50.0)), one_branch_report
    )
    assert floor_msg is not None
    assert "below --pgdorm-sql-cov-fail-under=50.0%" in floor_msg
