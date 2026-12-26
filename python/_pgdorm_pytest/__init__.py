"""Lazy `pytest11` bootstrap shim for `pgdorm` structural SQL AST branch coverage.

Lives outside `pgdorm/` so pytest plugin discovery never imports `pgdorm` before
`pytest-cov` starts coverage measurement.
"""

from collections.abc import Generator, Iterator
from typing import Protocol

import pytest


class _PytestPluginProto(Protocol):
    def pytest_configure(self, config: pytest.Config) -> None: ...
    def pytest_testnodedown(self, node: object, error: object) -> None: ...
    def pytest_sessionfinish(self, session: pytest.Session) -> None: ...
    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter, config: pytest.Config
    ) -> None: ...
    def pytest_unconfigure(self, config: pytest.Config) -> None: ...
    def sql_cov_impl(self, request: pytest.FixtureRequest | None = None) -> Iterator[object]: ...


def _plugin() -> _PytestPluginProto:
    from pgdorm.testing import _pytest_plugin  # noqa: PLC0415 — defer pgdorm import until used

    return _pytest_plugin


def _is_enabled(config: pytest.Config) -> bool:
    return bool(
        getattr(config.option, "pgdorm_sql_cov", False)
        or getattr(config.option, "pgdorm_sql_cov_source", None)
        or getattr(config.option, "pgdorm_sql_cov_omit", None)
        or getattr(config.option, "pgdorm_sql_cov_fail_under", None) is not None
        or getattr(config.option, "pgdorm_sql_cov_fail_on_probe_error", False)
        or getattr(config.option, "pgdorm_sql_cov_fail_on_unprobeable", False)
        or getattr(config.option, "pgdorm_sql_cov_fail_on_stale_ack", False)
        or getattr(config.option, "pgdorm_sql_cov_baseline", None) is not None
        or getattr(config.option, "pgdorm_sql_cov_fail_on_regression", False)
        or getattr(config.option, "pgdorm_sql_cov_report", None)
        or getattr(config.option, "pgdorm_sql_cov_strict", False)
        or getattr(config.option, "pgdorm_sql_cov_exact_counts", False)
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
        "--pgdorm-sql-cov-omit",
        action="append",
        default=[],
        metavar="GLOB",
        help="Repeatable glob pattern excluding matching callsites from SQL coverage.",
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
        "--pgdorm-sql-cov-fail-on-stale-ack",
        action="store_true",
        default=False,
        help=(
            "Fail test run if any now-probeable query still carries a stale "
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
        "--pgdorm-sql-cov-strict",
        action="store_true",
        default=False,
        help=(
            "Enable opt-in strict SQL branch coverage profile "
            "(INNER JOIN, LIMIT/OFFSET, DISTINCT, array predicates). Auto-enables collection."
        ),
    )
    group.addoption(
        "--pgdorm-sql-cov-exact-counts",
        action="store_true",
        default=False,
        help=(
            "Keep running shadow probes even after a query reaches full branch saturation "
            "to maintain exact per-branch hit counts. Auto-enables collection."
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


def pytest_addoption(parser: pytest.Parser) -> None:
    _add_sql_cov_options(parser)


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
    config.addinivalue_line(
        "markers",
        "sql_cov(**kwargs): configure per-test sql_cov fixture options (sources, omit, ...)",
    )
    if _is_enabled(config):
        _plugin().pytest_configure(config)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if not isinstance(config, pytest.Config):
        return
    if _is_enabled(config):
        _plugin().pytest_testnodedown(node, error)


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _is_enabled(session.config):
        _plugin().pytest_sessionfinish(session)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    if _is_enabled(config):
        _plugin().pytest_terminal_summary(terminalreporter, config)


def pytest_unconfigure(config: pytest.Config) -> None:
    if _is_enabled(config):
        _plugin().pytest_unconfigure(config)


@pytest.fixture
def sql_cov(request: pytest.FixtureRequest | None = None) -> Iterator[object]:
    """Function-scoped recorder yielding structural SQL branch coverage for one test."""
    yield from _plugin().sql_cov_impl(request)
