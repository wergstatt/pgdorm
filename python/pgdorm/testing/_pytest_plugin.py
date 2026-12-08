"""Pytest plugin (`pytest11` entry point) for structural SQL AST branch coverage."""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from pgdorm.typing import SqlCoverageRecorder, SqlCoverageReport

_XDIST_PAYLOAD_KEY = "pgdorm_sql_cov"
_JSON_PREFIX = "json:"


@dataclass(frozen=True, kw_only=True, slots=True)
class _CliOptions:
    enabled: bool
    sources: tuple[str, ...]
    fail_under: float | None
    show_term: bool
    show_missing: bool
    json_paths: tuple[Path, ...]


class _PluginState:
    __slots__ = (
        "failure_reason",
        "final_report",
        "incomplete_workers",
        "is_worker",
        "options",
        "recorder",
        "worker_reports",
    )

    def __init__(
        self,
        options: _CliOptions,
        recorder: SqlCoverageRecorder,
        *,
        is_worker: bool,
    ) -> None:
        self.options = options
        self.recorder = recorder
        self.is_worker = is_worker
        self.worker_reports: list[SqlCoverageReport] = []
        self.incomplete_workers: list[str] = []
        self.final_report: SqlCoverageReport | None = None
        self.failure_reason: str | None = None


_STATE_KEY = pytest.StashKey[_PluginState]()


def _parse_fail_under(raw: object) -> float | None:
    if raw is None:
        return None
    value = float(str(raw))
    if math.isnan(value) or value < 0.0 or value > 100.0:
        raise pytest.UsageError(
            f"--pgdorm-sql-cov-fail-under must be between 0 and 100 (got {value!r})."
        )
    return value


def _parse_report_specs(
    specs: Sequence[str], *, enabled: bool
) -> tuple[bool, bool, tuple[Path, ...]]:
    show_term = False
    show_missing = False
    json_paths: list[Path] = []
    for raw in specs:
        spec = raw.strip()
        if spec == "term":
            show_term = True
        elif spec == "term-missing":
            show_term = True
            show_missing = True
        elif spec.startswith(_JSON_PREFIX):
            path_text = spec.removeprefix(_JSON_PREFIX).strip()
            if not path_text:
                raise pytest.UsageError(
                    "--pgdorm-sql-cov-report='json:<path>' requires a non-empty file path."
                )
            json_paths.append(Path(path_text))
        else:
            raise pytest.UsageError(
                f"Invalid --pgdorm-sql-cov-report spec: {raw!r}. "
                "Expected 'term', 'term-missing', or 'json:<path>'."
            )
    if enabled and not specs:
        return True, True, ()
    return show_term, show_missing, tuple(json_paths)


def _parse_cli_options(config: pytest.Config) -> _CliOptions:
    flag_cov = bool(config.getoption("--pgdorm-sql-cov"))
    raw_sources: list[str] = list(config.getoption("--pgdorm-sql-cov-source") or ())
    sources = tuple(s.strip() for s in raw_sources if s.strip())
    fail_under = _parse_fail_under(config.getoption("--pgdorm-sql-cov-fail-under"))
    raw_reports: list[str] = list(config.getoption("--pgdorm-sql-cov-report") or ())
    enabled = flag_cov or fail_under is not None or bool(sources)
    show_term, show_missing, json_paths = _parse_report_specs(raw_reports, enabled=enabled)
    return _CliOptions(
        enabled=enabled,
        sources=sources,
        fail_under=fail_under,
        show_term=show_term,
        show_missing=show_missing,
        json_paths=json_paths,
    )


def _evaluate_fail_under(report: SqlCoverageReport, threshold: float | None) -> str | None:
    if threshold is None:
        return None
    if threshold > 0.0 and report.total_branches == 0:
        return (
            f"Required SQL branch coverage >= {threshold:.1f}%, "
            "but 0 coverable SQL branches were observed."
        )
    if report.total_branches > 0 and report.coverage_pct < threshold:
        return (
            f"SQL branch coverage {report.coverage_pct:.2f}% "
            f"({report.covered_branches}/{report.total_branches}) "
            f"is below --pgdorm-sql-cov-fail-under={threshold:.1f}%."
        )
    return None


def _store_worker_payload(config: pytest.Config, report: SqlCoverageReport) -> None:
    workeroutput: object = getattr(config, "workeroutput", None)
    if isinstance(workeroutput, dict):
        workeroutput[_XDIST_PAYLOAD_KEY] = report.to_payload()


def pytest_addoption(parser: pytest.Parser) -> None:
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
        "--pgdorm-sql-cov-report",
        action="append",
        default=[],
        metavar="SPEC",
        help="Repeatable report spec: 'term', 'term-missing' (default), or 'json:<path>'.",
    )


def pytest_configure(config: pytest.Config) -> None:
    options = _parse_cli_options(config)
    if not options.enabled:
        return
    recorder = SqlCoverageRecorder(sources=options.sources)
    recorder.install_session()
    is_worker = hasattr(config, "workerinput")
    config.stash[_STATE_KEY] = _PluginState(options, recorder, is_worker=is_worker)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if not isinstance(config, pytest.Config):
        return
    state = config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    workeroutput: object = getattr(node, "workeroutput", None)
    payload: object = (
        workeroutput.get(_XDIST_PAYLOAD_KEY) if isinstance(workeroutput, Mapping) else None
    )
    if isinstance(payload, Mapping):
        state.worker_reports.append(SqlCoverageReport.from_payload(payload))
    elif error is not None:
        gateway: object = getattr(node, "gateway", None)
        worker_id = str(getattr(gateway, "id", "unknown"))
        state.incomplete_workers.append(f"{worker_id}: {error}")


def pytest_sessionfinish(session: pytest.Session) -> None:
    state = session.config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    state.recorder.uninstall_session()
    local_report = state.recorder.report()
    if state.is_worker:
        _store_worker_payload(session.config, local_report)
        return

    merged = local_report
    for worker_report in state.worker_reports:
        merged = merged.merge(worker_report)
    state.final_report = merged

    for json_path in state.options.json_paths:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(merged.to_json(), encoding="utf-8")

    failure = _evaluate_fail_under(merged, state.options.fail_under)
    state.failure_reason = failure
    if failure is not None and session.exitstatus in (
        pytest.ExitCode.OK,
        pytest.ExitCode.NO_TESTS_COLLECTED,
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    state = config.stash.get(_STATE_KEY, None)
    if state is None or state.is_worker or state.final_report is None:
        return
    if state.options.show_term:
        terminalreporter.section("pgdorm SQL branch coverage", sep="-")
        terminalreporter.write_line(
            state.final_report.format_term(show_missing=state.options.show_missing)
        )
    for warning in state.incomplete_workers:
        terminalreporter.write_line(
            f"WARNING: incomplete xdist SQL coverage worker ({warning})",
            yellow=True,
        )
    if state.failure_reason is not None:
        terminalreporter.write_line(f"FAIL: {state.failure_reason}", red=True, bold=True)


def pytest_unconfigure(config: pytest.Config) -> None:
    state = config.stash.get(_STATE_KEY, None)
    if state is not None:
        state.recorder.uninstall_session()


@pytest.fixture
def sql_cov() -> Iterator[SqlCoverageRecorder]:
    """Function-scoped recorder yielding structural SQL branch coverage for one test."""
    recorder = SqlCoverageRecorder()
    with recorder:
        yield recorder
