"""Unit tests for SQL AST branch coverage reporting, merge invariants, and attribution."""

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

from pgdorm.query._internal import compile_statement
from pgdorm.testing import SqlCallsite, SqlCoverageConfig, SqlCoverageRecorder, sql_coverage
from tests.unit.testing._plugin_helpers import _subprocess_env_without_cov
from tests.unit.testing._sql_cov_helpers import load_sql_cov_internal

pytestmark = pytest.mark.unit


def _assert_prepared_attributed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pkg_name: str,
    files: dict[str, str],
    attr_name: str,
    bind_args: tuple[object, ...],
    bind_kwargs: dict[str, object],
) -> None:
    pkg_dir = tmp_path / pkg_name
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    queries_py = pkg_dir / "queries.py"
    for rel, body in files.items():
        (tmp_path / rel).write_text(body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        mod = importlib.import_module(f"{pkg_name}.queries")
        bound = getattr(mod, attr_name).bind(*bind_args, **bind_kwargs)
        compiled = compile_statement(bound)
        with sql_coverage(SqlCoverageConfig(sources=(pkg_name,))) as cov:
            _, pending = load_sql_cov_internal().prepare_query_probe(bound, compiled)
            assert pending is not None
            assert any(
                rec is cov and Path(cs[0].file).resolve() == queries_py.resolve()
                for rec, cs in pending.targets
                if cs
            )
    finally:
        for key in [
            m
            for m in sys.modules
            if m == pkg_name or m.startswith(f"{pkg_name}.") or m == "adv_dec_helper"
        ]:
            sys.modules.pop(key, None)


def test_sources_resolution_symlinks_sibling_prefix_and_missing_modules(tmp_path: Path) -> None:
    real_app, sibling_app = tmp_path / "real_app", tmp_path / "real_app_extra"
    real_app.mkdir()
    sibling_app.mkdir()
    real_q, sibling_q = (real_app / "queries.py").resolve(), (sibling_app / "queries.py").resolve()
    real_q.write_text("# queries\n", encoding="utf-8")
    sibling_q.write_text("# sibling\n", encoding="utf-8")
    link_app = tmp_path / "linked_app"
    link_app.symlink_to(real_app)

    cs_real = SqlCallsite(file=str(real_q), line=1, function="q")
    cs_sibling = SqlCallsite(file=str(sibling_q), line=1, function="q")
    rec_link = SqlCoverageRecorder(SqlCoverageConfig(sources=(str(link_app),)))
    assert rec_link._match_callsites(cs_real, None) == (cs_real,)
    assert rec_link._match_callsites(cs_sibling, None) is None
    assert (
        SqlCoverageRecorder(
            SqlCoverageConfig(sources=("definitely_nonexistent_pkg_987654",))
        )._match_callsites(cs_real, None)
        is None
    )


def test_relative_source_path_respects_cwd_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qs: list[Path] = []
    for name in ("run1", "run2"):
        d = tmp_path / name / "rel_cov_app"
        d.mkdir(parents=True)
        q = (d / "queries.py").resolve()
        q.write_text(f"# {name}\n", encoding="utf-8")
        qs.append(q)

    with monkeypatch.context() as m:
        m.chdir(tmp_path / "run1")
        rec1 = SqlCoverageRecorder(SqlCoverageConfig(sources=("rel_cov_app",)))
        assert (
            rec1._match_callsites(SqlCallsite(file=str(qs[0]), line=1, function="f"), None)
            is not None
        )

    with monkeypatch.context() as m:
        m.chdir(tmp_path / "run2")
        rec2 = SqlCoverageRecorder(SqlCoverageConfig(sources=("rel_cov_app",)))
        assert (
            rec2._match_callsites(SqlCallsite(file=str(qs[1]), line=1, function="f"), None)
            is not None
        )
        assert (
            rec2._match_callsites(SqlCallsite(file=str(qs[0]), line=1, function="f"), None) is None
        )


@pytest.mark.parametrize(
    ("pkg_name", "files", "attr_name", "bind_args", "bind_kwargs"),
    [
        (
            "adv_pkg_callable_a",
            {
                "adv_pkg_callable_a/queries.py": (
                    "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
                    "FIND_GUEST_FN = pgd.prepare(\n"
                    "    lambda email: pgd.select(Guest).where(Guest.email == email)\n"
                    ")\n"
                )
            },
            "FIND_GUEST_FN",
            ("jumbo@savanna.org",),
            {},
        ),
        (
            "adv_pkg_stmt_a",
            {
                "adv_pkg_stmt_a/queries.py": (
                    "import pgdorm as pgd\nfrom tests.test_support.dorm import Guest\n"
                    "FIND_GUEST_STMT = pgd.prepare(\n"
                    "    pgd.select(Guest).where(Guest.email == pgd.param('email', str))\n"
                    ")\n"
                )
            },
            "FIND_GUEST_STMT",
            (),
            {"email": "jumbo@savanna.org"},
        ),
        (
            "adv_pkg_dec_a",
            {
                "adv_dec_helper.py": (
                    "import functools\n"
                    "def tag_factory(fn):\n"
                    "    @functools.wraps(fn)\n"
                    "    def _wrapped(*args, **kwargs): return fn(*args, **kwargs)\n"
                    "    return _wrapped\n"
                ),
                "adv_pkg_dec_a/queries.py": (
                    "import pgdorm as pgd\nfrom adv_dec_helper import tag_factory\n"
                    "from tests.test_support.dorm import Guest\n"
                    "@tag_factory\n"
                    "def _find_guest(email):\n"
                    "    return pgd.select(Guest).where(Guest.email == email)\n"
                    "FIND_GUEST_DEC = pgd.prepare(_find_guest)\n"
                ),
            },
            "FIND_GUEST_DEC",
            ("jumbo@savanna.org",),
            {},
        ),
    ],
)
def test_prepared_query_attributed_to_defining_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pkg_name: str,
    files: dict[str, str],
    attr_name: str,
    bind_args: tuple[object, ...],
    bind_kwargs: dict[str, object],
) -> None:
    _assert_prepared_attributed(
        tmp_path, monkeypatch, pkg_name, files, attr_name, bind_args, bind_kwargs
    )


def test_pytest_cov_and_pgdorm_sql_cov_together_clean_100_pct(tmp_path: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=-q",
            "--cov=pgdorm.runtime._sql_cov._report_model",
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
    for warn in ("module-not-measured", "already-imported", "CoverageWarning"):
        assert warn not in combined
