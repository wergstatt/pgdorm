"""Lazy `pytest11` entry-point shim for `pgdorm` SQL branch coverage.

Deliberately avoids importing `pgdorm` at plugin-discovery time so `pytest-cov`
can install its trace hooks before any `pgdorm` module is imported.
"""

from collections.abc import Generator, Iterator
from importlib import import_module
from typing import Any

import pytest


def _plugin() -> Any:
    return import_module("pgdorm.testing._pytest_plugin")


def pytest_addoption(parser: Any) -> None:
    group = parser.getgroup("pgdorm", "pgdorm PostgreSQL testing & SQL AST branch coverage")
    group.addoption(
        "--pgdorm-dsn",
        action="store",
        default=None,
        metavar="DSN",
        help="PostgreSQL connection DSN for pgdorm.testing.make_db_fixtures().",
    )
    group.addoption(
        "--pgdorm-keep-db-on-failure",
        action="store_true",
        default=False,
        help="Keep isolated test databases/schemas when a test fails for post-mortem inspection.",
    )
    group.addoption(
        "--pgdorm-fresh-container",
        action="store_true",
        default=False,
        help="Start an ephemeral Docker container instead of reusing a warm labelled container.",
    )
    group.addoption(
        "--pgdorm-sql-cov",
        action="store_true",
        default=False,
        help="Enable structural SQL AST branch coverage during the pytest session.",
    )
    group.addoption(
        "--pgdorm-sql-cov-source",
        action="append",
        default=[],
        metavar="PATH_OR_PKG",
        help="Attribute SQL coverage only to callsites under this package or path (repeatable).",
    )
    group.addoption(
        "--pgdorm-sql-cov-omit",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude callsites matching this fnmatch glob pattern (repeatable).",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-under",
        action="store",
        type=float,
        default=None,
        metavar="MIN_PCT",
        help="Fail the session if SQL branch coverage is below MIN_PCT (0..100).",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-probe-error",
        action="store_true",
        default=False,
        help="Fail the session if any query recorded SQL coverage probe errors.",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-unprobeable",
        action="store_true",
        default=False,
        help="Fail if any unprobeable query lacks .allow_unprobeable(reason=...).",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-stale-ack",
        action="store_true",
        default=False,
        help="Fail if any probeable query carries a stale .allow_unprobeable(...).",
    )
    group.addoption(
        "--pgdorm-sql-cov-strict",
        action="store_true",
        default=False,
        help="Enable strict SQL branch extraction (INNER JOIN, LIMIT, DISTINCT, = ANY).",
    )
    group.addoption(
        "--pgdorm-sql-cov-exact-counts",
        action="store_true",
        default=False,
        help="Keep running shadow probes past 100% saturation for exact hit counts.",
    )
    group.addoption(
        "--pgdorm-sql-cov-baseline",
        action="store",
        default=None,
        metavar="PATH",
        help="Compare session SQL coverage against a saved JSON baseline report.",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-regression",
        action="store_true",
        default=False,
        help="Fail if SQL coverage regresses relative to --pgdorm-sql-cov-baseline.",
    )
    group.addoption(
        "--pgdorm-sql-cov-base-dir",
        action="store",
        default=None,
        metavar="DIR",
        help="Base directory for relative POSIX paths in exported coverage reports.",
    )
    group.addoption(
        "--pgdorm-sql-cov-report",
        action="append",
        default=[],
        metavar="SPEC",
        help=(
            "Report format: term, term-missing, json:P, lcov:P, "
            "cobertura:P, codequality:P, probes:P."
        ),
    )


def _is_enabled_from_options(config: Any) -> bool:
    opt = config.option
    return bool(
        getattr(opt, "pgdorm_sql_cov", False)
        or getattr(opt, "pgdorm_sql_cov_source", None)
        or getattr(opt, "pgdorm_sql_cov_omit", None)
        or getattr(opt, "pgdorm_sql_cov_fail_under", None) is not None
        or getattr(opt, "pgdorm_sql_cov_fail_on_probe_error", False)
        or getattr(opt, "pgdorm_sql_cov_fail_on_unprobeable", False)
        or getattr(opt, "pgdorm_sql_cov_fail_on_stale_ack", False)
        or getattr(opt, "pgdorm_sql_cov_strict", False)
        or getattr(opt, "pgdorm_sql_cov_exact_counts", False)
        or getattr(opt, "pgdorm_sql_cov_baseline", None) is not None
        or getattr(opt, "pgdorm_sql_cov_fail_on_regression", False)
        or getattr(opt, "pgdorm_sql_cov_report", None)
    )


def pytest_configure(config: Any) -> None:
    config.addinivalue_line(
        "markers",
        "sql_cov(**kwargs): Override per-test `sql_cov` fixture configuration.",
    )
    if _is_enabled_from_options(config):
        _plugin().pytest_configure(config)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    cfg = getattr(node, "config", None)
    if cfg is not None and _is_enabled_from_options(cfg):
        _plugin().pytest_testnodedown(node, error)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Generator[None, Any]:
    del call
    outcome = yield
    rep = outcome.get_result()
    if getattr(rep, "when", None) in ("setup", "call") and getattr(rep, "failed", False):
        item._pgdorm_test_failed = True


def pytest_sessionfinish(session: Any) -> None:
    if _is_enabled_from_options(session.config):
        _plugin().pytest_sessionfinish(session)


def pytest_terminal_summary(terminalreporter: Any, config: Any) -> None:
    if _is_enabled_from_options(config):
        _plugin().pytest_terminal_summary(terminalreporter, config)


def pytest_unconfigure(config: Any) -> None:
    if _is_enabled_from_options(config):
        _plugin().pytest_unconfigure(config)


@pytest.fixture
def sql_cov(request: pytest.FixtureRequest | None = None) -> Iterator[Any]:
    plugin = _plugin()
    recorder = (
        plugin.make_sql_cov_recorder(request)
        if request is not None
        else plugin.make_default_sql_cov_recorder()
    )
    with recorder:
        yield recorder


__all__ = [
    "pytest_addoption",
    "pytest_configure",
    "pytest_sessionfinish",
    "pytest_terminal_summary",
    "pytest_testnodedown",
    "pytest_unconfigure",
    "sql_cov",
]
