"""Lazy `pytest11` bootstrap shim for `pgdorm` structural SQL AST & wire branch coverage.

Lives outside `pgdorm/` so pytest plugin discovery never imports `pgdorm` before
`pytest-cov` starts coverage measurement.
"""

from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager

import pytest

lazy from pgdorm.testing import _pytest_plugin, _wirecov_pytest
lazy from pgdorm.typing import SqlCoverageRecorder


def _is_enabled(config: pytest.Config) -> bool:
    return bool(
        getattr(config.option, "pgdorm_sql_cov", False)
        or getattr(config.option, "pgdorm_sql_cov_source", None)
        or getattr(config.option, "pgdorm_sql_cov_fail_under", None) is not None
        or getattr(config.option, "pgdorm_sql_cov_fail_on_probe_error", False)
        or getattr(config.option, "pgdorm_sql_cov_fail_on_unprobeable", False)
        or getattr(config.option, "pgdorm_sql_cov_baseline", None) is not None
        or getattr(config.option, "pgdorm_sql_cov_fail_on_regression", False)
        or getattr(config.option, "pgdorm_sql_cov_report", None)
    )


def _is_wirecov_enabled(config: pytest.Config) -> bool:
    return bool(
        getattr(config.option, "wirecov", False)
        or getattr(config.option, "wirecov_dsn", None)
        or getattr(config.option, "wirecov_fail_under", None) is not None
        or getattr(config.option, "wirecov_fail_on_probe_error", False)
        or getattr(config.option, "wirecov_fail_on_unprobeable", False)
        or getattr(config.option, "wirecov_baseline", None) is not None
        or getattr(config.option, "wirecov_fail_on_regression", False)
        or getattr(config.option, "wirecov_report", None)
    )


def _add_sql_cov_options(parser: pytest.Parser) -> None:
    group = parser.getgroup("pgdorm", "PostgreSQL structural SQL AST branch coverage")
    group.addoption(
        "--pgdorm-sql-cov",
        action="store_true",
        default=False,
        help="Enable session-wide structural SQL AST branch coverage.",
    )
    group.addoption(
        "--pgdorm-sql-cov-source",
        action="append",
        default=[],
        metavar="PKG_OR_PATH",
        help="Repeatable package or path filter for SQL coverage attribution (mirrors --cov).",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-under",
        action="store",
        type=float,
        default=None,
        metavar="MIN",
        help="Fail test run if SQL branch coverage is below MIN (0..100). Auto-enables collection.",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-probe-error",
        action="store_true",
        default=False,
        help="Fail test run if any SQL coverage probe raised an error. Auto-enables collection.",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-unprobeable",
        action="store_true",
        default=False,
        help=(
            "Fail test run if any executed query is unprobeable without "
            ".allow_unprobeable(reason=...). Auto-enables collection."
        ),
    )
    group.addoption(
        "--pgdorm-sql-cov-base-dir",
        action="store",
        default=None,
        metavar="DIR",
        help="Base directory for repo-relative POSIX paths in exported SQL coverage reports.",
    )
    group.addoption(
        "--pgdorm-sql-cov-report",
        action="append",
        default=[],
        metavar="SPEC",
        help=(
            "Repeatable report spec: 'term', 'term-missing' (default), 'json:<path>', "
            "'lcov:<path>', 'cobertura:<path>', 'codequality:<path>', or 'probes:<path>'."
        ),
    )
    group.addoption(
        "--pgdorm-sql-cov-baseline",
        action="store",
        default=None,
        metavar="JSON_PATH",
        help="Path to baseline SQL coverage JSON report to diff against. Auto-enables collection.",
    )
    group.addoption(
        "--pgdorm-sql-cov-fail-on-regression",
        action="store_true",
        default=False,
        help=(
            "Fail test run if SQL coverage regresses vs --pgdorm-sql-cov-baseline. "
            "Auto-enables collection."
        ),
    )
    group.addoption(
        "--pgdorm-dsn",
        action="store",
        default=None,
        metavar="DSN",
        help="External PostgreSQL 18+ DSN for pgdorm.testing.make_db_fixtures().",
    )
    group.addoption(
        "--pgdorm-keep-db-on-failure",
        action="store_true",
        default=False,
        help="Preserve per-test databases/schemas on failure in pgdorm.testing.make_db_fixtures().",
    )
    group.addoption(
        "--pgdorm-strict-leaks",
        action="store_true",
        default=False,
        help="Raise RuntimeError on leaked pool connections in pgdorm.testing.make_db_fixtures().",
    )


def _add_wirecov_options(parser: pytest.Parser) -> None:
    group = parser.getgroup("wirecov", "PostgreSQL wire-level SQL AST branch coverage")
    group.addoption(
        "--wirecov",
        "--pgdorm-wirecov",
        dest="wirecov",
        action="store_true",
        default=False,
        help="Start a PostgreSQL wire-level SQL branch coverage proxy for the test session.",
    )
    group.addoption(
        "--wirecov-dsn",
        action="store",
        default=None,
        metavar="DSN",
        help="Upstream PostgreSQL DSN for --wirecov (defaults to $DATABASE_URL).",
    )
    group.addoption(
        "--wirecov-dsn-env",
        action="append",
        default=[],
        metavar="ENV_VAR",
        help="Repeatable env var(s) to point at the proxy DSN (default: DATABASE_URL).",
    )
    group.addoption(
        "--wirecov-report",
        action="append",
        default=[],
        metavar="SPEC",
        help=(
            "Repeatable report spec: 'term', 'term-missing' (default), 'json:<path>', "
            "'lcov:<path>', 'cobertura:<path>', 'codequality:<path>', or 'probes:<path>'."
        ),
    )
    group.addoption(
        "--wirecov-fail-under",
        action="store",
        type=float,
        default=None,
        metavar="MIN",
        help="Fail if wire SQL branch coverage is below MIN (0..100). Auto-enables --wirecov.",
    )
    group.addoption(
        "--wirecov-fail-on-probe-error",
        action="store_true",
        default=False,
        help="Fail if any SQL coverage probe raised an error. Auto-enables --wirecov.",
    )
    group.addoption(
        "--wirecov-fail-on-unprobeable",
        action="store_true",
        default=False,
        help="Fail if any executed query is unprobeable. Auto-enables --wirecov.",
    )
    group.addoption(
        "--wirecov-base-dir",
        action="store",
        default=None,
        metavar="DIR",
        help="Base directory for repo-relative POSIX paths in exported reports.",
    )
    group.addoption(
        "--wirecov-baseline",
        action="store",
        default=None,
        metavar="JSON_PATH",
        help="Baseline SQL coverage JSON report to diff against. Auto-enables --wirecov.",
    )
    group.addoption(
        "--wirecov-fail-on-regression",
        action="store_true",
        default=False,
        help="Fail if wire SQL coverage regresses vs --wirecov-baseline. Auto-enables --wirecov.",
    )
    group.addoption(
        "--wirecov-annotate",
        action="store",
        default="auto",
        metavar="MODE",
        help=(
            "Callsite SQL comment injection: 'auto' (default), 'off', or comma-separated "
            "drivers (sqlalchemy,psycopg,asyncpg,django)."
        ),
    )
    group.addoption(
        "--wirecov-include-pg-catalog",
        action="store_true",
        default=False,
        help="Include pg_catalog / information_schema introspection queries in coverage.",
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    _add_sql_cov_options(parser)
    _add_wirecov_options(parser)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[object],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    rep = yield
    if call.when == "call" and rep.failed:
        item.__dict__["_pgdorm_call_failed"] = True
    return rep


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    if _is_enabled(config):
        _pytest_plugin.pytest_configure(config)
    if _is_wirecov_enabled(config):
        _wirecov_pytest.configure(config)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if not isinstance(config, pytest.Config):
        return
    if _is_enabled(config):
        _pytest_plugin.pytest_testnodedown(node, error)
    if _is_wirecov_enabled(config):
        _wirecov_pytest.testnodedown(node, error)


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _is_enabled(session.config):
        _pytest_plugin.pytest_sessionfinish(session)
    if _is_wirecov_enabled(session.config):
        _wirecov_pytest.sessionfinish(session)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    if _is_enabled(config):
        _pytest_plugin.pytest_terminal_summary(terminalreporter, config)
    if _is_wirecov_enabled(config):
        _wirecov_pytest.terminal_summary(terminalreporter, config)


def pytest_unconfigure(config: pytest.Config) -> None:
    if _is_enabled(config):
        _pytest_plugin.pytest_unconfigure(config)
    if _is_wirecov_enabled(config):
        _wirecov_pytest.unconfigure(config)


@pytest.fixture
def sql_cov() -> Iterator[SqlCoverageRecorder]:
    """Function-scoped recorder yielding structural SQL branch coverage for one test."""
    recorder = SqlCoverageRecorder()
    with recorder:
        yield recorder


@pytest.fixture(scope="session")
def wirecov_dsn(request: pytest.FixtureRequest) -> str:
    """Return the active wirecov proxy DSN (or upstream DSN when `--wirecov` is off)."""
    return _wirecov_pytest.resolve_wirecov_dsn(request.config)


@pytest.fixture(scope="session")
def wirecov_proxy(
    request: pytest.FixtureRequest,
) -> Callable[[str], AbstractContextManager[str]]:
    """Session factory yielding a proxied DSN for dynamically started PostgreSQL instances."""

    def _wrap(upstream_dsn: str) -> AbstractContextManager[str]:
        return _wirecov_pytest.open_wirecov_proxy(request.config, upstream_dsn)

    return _wrap
