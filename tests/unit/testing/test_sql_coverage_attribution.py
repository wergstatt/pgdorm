"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

import importlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pgdorm.query._internal import compile_statement
from pgdorm.testing import (
    SqlCallsite,
    SqlCoverageConfig,
    SqlCoverageRecorder,
    sql_coverage,
)
from tests.unit.testing._plugin_helpers import (
    _subprocess_env_without_cov,
)

pytestmark = pytest.mark.unit


def _load_sql_cov_internal() -> Any:
    rec = importlib.import_module("pgdorm.runtime._sql_cov._recorder")
    cov = importlib.import_module("pgdorm.runtime._sql_cov._sql_cov")
    runner = importlib.import_module("pgdorm.runtime._sql_cov._probe_runner")
    return type(
        "_Cov",
        (),
        {
            "_STATE": cov._STATE,
            "_SCOPED_RECORDERS": cov._SCOPED_RECORDERS,
            "CoverageSchemaSpec": rec.CoverageSchemaSpec,
            "prepare_query_probe": staticmethod(runner.prepare_query_probe),
        },
    )()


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

    rec_link = SqlCoverageRecorder(SqlCoverageConfig(sources=(str(link_app),)))
    assert rec_link._match_callsites(cs_real, None) == (cs_real,)
    assert rec_link._match_callsites(cs_sibling, None) is None

    rec_missing = SqlCoverageRecorder(
        SqlCoverageConfig(sources=("definitely_nonexistent_pkg_987654",))
    )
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

    with monkeypatch.context() as m:
        m.chdir(run1)
        rec1 = SqlCoverageRecorder(SqlCoverageConfig(sources=("rel_cov_app",)))
        assert (
            rec1._match_callsites(SqlCallsite(file=str(q1), line=1, function="f"), None) is not None
        )

    with monkeypatch.context() as m:
        m.chdir(run2)
        rec2 = SqlCoverageRecorder(SqlCoverageConfig(sources=("rel_cov_app",)))
        assert (
            rec2._match_callsites(SqlCallsite(file=str(q2), line=1, function="f"), None) is not None
        )
        assert rec2._match_callsites(SqlCallsite(file=str(q1), line=1, function="f"), None) is None


def test_prepared_callable_defined_in_module_a_attributed_when_run_in_module_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg_a = tmp_path / "adv_pkg_callable_a"
    pkg_a.mkdir()
    (pkg_a / "__init__.py").write_text("", encoding="utf-8")
    queries_py = pkg_a / "queries.py"
    queries_py.write_text(
        "import pgdorm as pgd\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_GUEST_FN = pgd.prepare(\n"
        "    lambda email: pgd.select(Guest).where(Guest.email == email)\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_callable_a.queries")
        bound = mod_a.FIND_GUEST_FN.bind("jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(SqlCoverageConfig(sources=("adv_pkg_callable_a",))) as cov:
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
        "import pgdorm as pgd\n"
        "from tests.test_support.dorm import Guest\n"
        "FIND_GUEST_STMT = pgd.prepare(\n"
        "    pgd.select(Guest).where(Guest.email == pgd.param('email', str))\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_stmt_a.queries")
        bound = mod_a.FIND_GUEST_STMT.bind(email="jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(SqlCoverageConfig(sources=("adv_pkg_stmt_a",))) as cov:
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
        "import pgdorm as pgd\n"
        "from adv_dec_helper import tag_factory\n"
        "from tests.test_support.dorm import Guest\n"
        "@tag_factory\n"
        "def _find_guest(email):\n"
        "    return pgd.select(Guest).where(Guest.email == email)\n"
        "FIND_GUEST_DEC = pgd.prepare(_find_guest)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod_a = importlib.import_module("adv_pkg_dec_a.queries")
        bound = mod_a.FIND_GUEST_DEC.bind("jumbo@savanna.org")
        compiled = compile_statement(bound)
        with sql_coverage(SqlCoverageConfig(sources=("adv_pkg_dec_a",))):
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


def test_pytest_cov_and_pgdorm_sql_cov_together_clean_100_pct(tmp_path: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=-q",
            "--cov=pgdorm.runtime._sql_cov._report_model",
            "--cov=pgdorm.runtime._sql_cov._report_merge",
            "--cov=pgdorm.runtime._sql_cov._sql_cov_report",
            "--cov-branch",
            "--cov-fail-under=100",
            "--pgdorm-sql-cov",
            "--pgdorm-sql-cov-fail-under=0",
            "tests/unit/runtime/test_sql_coverage_unit.py",
            "tests/unit/runtime/test_sql_coverage_validation.py",
            "tests/unit/runtime/test_sql_coverage_export.py",
            "tests/unit/runtime/test_sql_coverage_prepared_xdist.py",
            "tests/unit/runtime/test_sql_coverage_inspect.py",
            "tests/unit/runtime/test_sql_coverage_inspect_profiles.py",
            "tests/unit/testing/test_sql_coverage_plugin_cli.py",
            "tests/unit/testing/test_sql_coverage_plugin_xdist.py",
            "tests/unit/testing/test_sql_coverage_plugin_reports.py",
        ],
        env=_subprocess_env_without_cov(coverage_file=tmp_path / ".coverage"),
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
