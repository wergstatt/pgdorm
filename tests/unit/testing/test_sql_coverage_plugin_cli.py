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
    normalize_sql_for_docs,
    sql_coverage,
)
from tests.test_support.sql_cov_helpers import make_branch, make_query
from tests.unit.testing._plugin_helpers import (
    _make_config,
    _PluginProto,
    _sample_report,
)
from tests.unit.testing._sql_cov_helpers import load_plugin, run_plugin_session


def test_sql_coverage_context_manager_and_exports() -> None:
    assert SqlBranchKind.WHERE_PREDICATE.value == "where_predicate"
    with sql_coverage(SqlCoverageConfig(sources=("pgdorm",), include_internal=True)) as cov:
        assert isinstance(cov, SqlCoverageRecorder)
        report = cov.report()
        assert isinstance(report, SqlCoverageReport)
        assert report.total_branches == 0


@pytest.mark.parametrize(
    "bad_arg",
    [
        "--pgdorm-sql-cov-fail-under=-1",
        "--pgdorm-sql-cov-fail-under=101",
        "--pgdorm-sql-cov-fail-under=nan",
        "--pgdorm-sql-cov-report=html",
        "--pgdorm-sql-cov-report=json:",
        "--pgdorm-sql-cov-report=lcov:",
        "--pgdorm-sql-cov-report=cobertura:",
        "--pgdorm-sql-cov-report=codequality:",
        "--pgdorm-sql-cov-report=probes:",
    ],
)
def test_plugin_cli_validation_errors(request: pytest.FixtureRequest, bad_arg: str) -> None:
    plugin = load_plugin(request.config)
    with pytest.raises(pytest.UsageError):
        plugin.pytest_configure(_make_config(plugin, [bad_arg]))


def test_plugin_disabled_is_noop(request: pytest.FixtureRequest) -> None:
    plugin = load_plugin(request.config)
    rc, reporter = run_plugin_session(plugin, [], [("gw0", {}, None)])
    assert (rc, reporter.sections, reporter.lines) == (pytest.ExitCode.OK, [], [])
    # Non-config worker node is ignored safely.
    from tests.unit.testing._plugin_helpers import _DummyWorkerNode

    cfg = _make_config(plugin, [])
    plugin.pytest_configure(cfg)
    plugin.pytest_testnodedown(_DummyWorkerNode("not-a-config"), None)
    plugin.pytest_unconfigure(cfg)


def test_plugin_fail_under_zero_branches_guard(request: pytest.FixtureRequest) -> None:
    plugin = load_plugin(request.config)
    rc_fail, rep_fail = run_plugin_session(plugin, ["--pgdorm-sql-cov-fail-under=80"])
    assert rc_fail == pytest.ExitCode.TESTS_FAILED
    assert any("0 coverable SQL branches" in line for line, _ in rep_fail.lines)

    rc_zero, rep_zero = run_plugin_session(plugin, ["--pgdorm-sql-cov-fail-under=0"])
    assert rc_zero == pytest.ExitCode.TESTS_FAILED
    assert any("0 coverable SQL branches" in line for line, _ in rep_zero.lines)

    rc_no_floor, _ = run_plugin_session(plugin, ["--pgdorm-sql-cov"])
    assert rc_no_floor == pytest.ExitCode.OK

    rc_int, _ = run_plugin_session(
        plugin, ["--pgdorm-sql-cov-fail-under=50"], exitstatus=pytest.ExitCode.INTERRUPTED
    )
    assert rc_int == pytest.ExitCode.INTERRUPTED


def test_sql_cov_fixture_yields_recorder(request: pytest.FixtureRequest) -> None:
    plugin = load_plugin(request.config)
    gen = plugin.sql_cov.__wrapped__()
    rec = next(gen)
    assert isinstance(rec, SqlCoverageRecorder)
    assert rec.report().total_branches == 0
    with pytest.raises(StopIteration):
        next(gen)


def test_sql_cov_combine_cli_and_floor_enforcement(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="At least one"):
        combine_sql_coverage([])

    p0, p1 = tmp_path / "part0.json", tmp_path / "part1.json"
    empty_p, err_p = tmp_path / "empty.json", tmp_path / "probe_err.json"
    out = tmp_path / "combined"
    outs = {
        "json": out / "merged.json",
        "lcov": out / "merged.lcov",
        "cobertura": out / "merged.xml",
        "codequality": out / "merged-cq.json",
        "probes": out / "merged-probes.sql",
    }
    branches = _sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0].branches
    p0.write_text(_sample_report(hit_mask=0b01, hit_counts=(1, 0)).to_json(), encoding="utf-8")
    p1.write_text(_sample_report(hit_mask=0b10, hit_counts=(0, 1)).to_json(), encoding="utf-8")
    empty_p.write_text(SqlCoverageReport().to_json(), encoding="utf-8")
    err_q = make_query(
        "err9999999999999", branches=branches, hit_mask=0b11, probe_errors=("probe crash",)
    )
    err_p.write_text(SqlCoverageReport(queries=(err_q,)).to_json(), encoding="utf-8")

    args = [str(p0), str(p1), "--base-dir", str(tmp_path), "--fail-under", "100"]
    for kind, path in outs.items():
        args.extend([f"--{kind}-out", str(path)])
    assert combine_main(args) == 0
    assert all(path.is_file() for path in outs.values())
    assert "pgdorm SQL Branch Coverage Probes" in outs["probes"].read_text(encoding="utf-8")
    assert (
        SqlCoverageReport.from_json(outs["json"].read_text(encoding="utf-8")).coverage_pct == 100.0
    )
    assert combine_main([str(p0), "--fail-under", "80", "--no-show-missing"]) == 1
    assert combine_main([str(empty_p), "--fail-under", "10"]) == 1
    assert combine_main([str(err_p), "--fail-under", "100"]) == 1
    assert combine_main([str(err_p), "--fail-under", "100", "--no-fail-on-probe-error"]) == 0


def test_fail_on_unprobeable_plugin_and_combine_cli(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    plugin = load_plugin(request.config)
    branches = _sample_report(hit_mask=0b11, hit_counts=(1, 1)).queries[0].branches
    q_unack = make_query(
        "unack00000000001", "SELECT random()", unprobeable_reason="volatile_function:random"
    )
    q_ack = make_query(
        "ack0000000000001",
        "SELECT uuidv7()",
        unprobeable_reason="volatile_function:uuidv7",
        unprobeable_ack_reason="health check",
    )
    q_stale = make_query(
        "stale00000000001", branches=branches, hit_mask=0b11, unprobeable_ack_reason="now probeable"
    )
    rep_unack = SqlCoverageReport(queries=(q_unack, q_stale))
    rep_ack = SqlCoverageReport(queries=(q_ack, q_stale))

    rc_fail, term_fail = run_plugin_session(
        plugin,
        ["--pgdorm-sql-cov-fail-on-unprobeable"],
        [("gw0", {"pgdorm_sql_cov": rep_unack.to_payload()}, None)],
    )
    assert rc_fail == pytest.ExitCode.TESTS_FAILED
    assert any("--pgdorm-sql-cov-fail-on-unprobeable" in ln for ln, _ in term_fail.lines)

    rc_ok, _ = run_plugin_session(
        plugin,
        ["--pgdorm-sql-cov-fail-on-unprobeable"],
        [("gw0", {"pgdorm_sql_cov": rep_ack.to_payload()}, None)],
    )
    assert rc_ok == pytest.ExitCode.OK

    p_unack, p_ack = tmp_path / "unack.json", tmp_path / "ack.json"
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

    custom_norm = normalize_sql_for_docs(sql, extra_schema_patterns=("dorm_(?:ro|rw)_[a-z0-9_]+",))
    assert '"dorm_ro_alpha".' not in custom_norm
    assert "JOIN room ON true" in custom_norm
    assert "'dorm_rw_beta'" not in custom_norm
    assert custom_norm.count("'<schema>'") == 2


def test_sql_cov_omit_globs_and_validation(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="bare str"), sql_coverage(SqlCoverageConfig(omit="*.py")):
        pass
    app_dir = tmp_path / "app"
    rec = SqlCoverageRecorder(
        SqlCoverageConfig(root=tmp_path, omit=("app/generated/**", "**/migrations/*.py"))
    )
    assert not rec._matches_callsite(
        SqlCallsite(file=app_dir / "generated/queries.py", line=10, function="fn")
    )
    assert not rec._matches_callsite(
        SqlCallsite(file=app_dir / "migrations/v1.py", line=10, function="fn")
    )
    assert rec._matches_callsite(SqlCallsite(file=app_dir / "service.py", line=10, function="fn"))


def test_sql_cov_fixture_dedup_inheritance_and_marker_overrides(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    plugin = load_plugin(request.config)
    entry_plugin = cast(_PluginProto, importlib.import_module("_pgdorm_pytest"))
    impl_mod = importlib.import_module("pgdorm.testing._pytest_plugin")

    gen = entry_plugin.sql_cov.__wrapped__()
    assert isinstance(next(gen), SqlCoverageRecorder)
    with pytest.raises(StopIteration):
        next(gen)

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

        def _req(
            target_cfg: pytest.Config, kwargs: Mapping[str, object] | None = None
        ) -> pytest.FixtureRequest:
            marker = type("_M", (), {"kwargs": kwargs})() if kwargs is not None else None
            node = type(
                "_N", (), {"get_closest_marker": lambda _s, n: marker if n == "sql_cov" else None}
            )()
            return cast(
                pytest.FixtureRequest, type("_R", (), {"config": target_cfg, "node": node})()
            )

        inherited = impl_mod.make_sql_cov_recorder(_req(cfg))
        assert (
            inherited._source_roots,
            inherited._omit,
            inherited._capture_probe_sql,
            inherited._root,
            inherited._strict,
            inherited._exact_counts,
        ) == (
            (),
            ("**/skip.py",),
            True,
            str(tmp_path.resolve()),
            True,
            True,
        )
        overridden = impl_mod.make_sql_cov_recorder(
            _req(
                cfg,
                {
                    "sources": "pgdorm",
                    "omit": ("*.tmp",),
                    "capture_probe_sql": False,
                    "root": tmp_path / "sub",
                    "strict": False,
                    "exact_counts": False,
                    "include_internal": True,
                    "include_unexecuted_prepared": True,
                },
            )
        )
        assert len(overridden._source_roots) >= 1
        assert (
            overridden._omit,
            overridden._capture_probe_sql,
            overridden._strict,
            overridden._exact_counts,
            overridden._include_internal,
            overridden._include_unexecuted_prepared,
        ) == (
            ("*.tmp",),
            False,
            False,
            False,
            True,
            True,
        )
        for bad_kw in ({"unknown": True}, {"sources": 123}, {"root": 123}):
            with pytest.raises(pytest.UsageError):
                impl_mod.make_sql_cov_recorder(_req(cfg, bad_kw))
        partial = impl_mod.make_sql_cov_recorder(_req(cfg, {"strict": False}))
        assert (partial._root, partial._strict) == (str(tmp_path.resolve()), False)
        str_root = impl_mod.make_sql_cov_recorder(_req(cfg, {"root": str(tmp_path / "sub2")}))
        assert str_root._root == str((tmp_path / "sub2").resolve())
    finally:
        plugin.pytest_unconfigure(cfg)

    plain_rec = impl_mod.make_sql_cov_recorder(_req(_make_config(plugin, [])))
    assert (plain_rec._strict, plain_rec._omit) == (False, ())

    one_branch = SqlCoverageReport(
        queries=(
            make_query(
                "h1", branches=(make_branch(0, sql_fragment="x > 0", description="x > 0 is true"),)
            ),
        )
    )
    floor_msg = impl_mod._evaluate_floor_gate(
        cast(Any, type("_S", (), {"fail_under": 50.0})()), one_branch
    )
    assert floor_msg is not None
    assert "below --pgdorm-sql-cov-fail-under=50.0%" in floor_msg
