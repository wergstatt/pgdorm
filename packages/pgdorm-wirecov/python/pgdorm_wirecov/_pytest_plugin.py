"""Lazy `pytest11` bootstrap shim for `pgdorm-wirecov` wire-level SQL branch coverage.

Avoids importing `pgdorm` or proxy machinery at plugin-discovery time so `pytest-cov`
starts measurement before any `pgdorm` module is loaded.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager

import pytest

lazy from pgdorm_wirecov import _pytest_impl


def _is_enabled(config: pytest.Config) -> bool:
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


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("wirecov", "PostgreSQL wire-level SQL AST branch coverage")
    group.addoption(
        "--wirecov",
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


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    if not _is_enabled(config):
        return
    _pytest_impl.configure(config)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if isinstance(config, pytest.Config) and _is_enabled(config):
        _pytest_impl.testnodedown(node, error)


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _is_enabled(session.config):
        _pytest_impl.sessionfinish(session)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    if _is_enabled(config):
        _pytest_impl.terminal_summary(terminalreporter, config)


def pytest_unconfigure(config: pytest.Config) -> None:
    if _is_enabled(config):
        _pytest_impl.unconfigure(config)


@pytest.fixture(scope="session")
def wirecov_dsn(request: pytest.FixtureRequest) -> str:
    """Return the active wirecov proxy DSN (or upstream DSN when `--wirecov` is off)."""
    return _pytest_impl.resolve_wirecov_dsn(request.config)


@pytest.fixture(scope="session")
def wirecov_proxy(
    request: pytest.FixtureRequest,
) -> Callable[[str], AbstractContextManager[str]]:
    """Session factory yielding a proxied DSN for dynamically started PostgreSQL instances."""

    def _wrap(upstream_dsn: str) -> AbstractContextManager[str]:
        return _pytest_impl.open_wirecov_proxy(request.config, upstream_dsn)

    return _wrap
