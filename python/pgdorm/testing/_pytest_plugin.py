"""Pytest plugin (`pytest11` entry point) for structural SQL AST branch coverage."""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from pgdorm.typing import SqlCoverageRecorder, SqlCoverageReport

_XDIST_PAYLOAD_KEY = "pgdorm_sql_cov"


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReportTargets:
    show_term: bool
    show_missing: bool
    json_paths: tuple[Path, ...]
    lcov_paths: tuple[Path, ...]
    cobertura_paths: tuple[Path, ...]
    codequality_paths: tuple[Path, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class _CliOptions:
    enabled: bool
    sources: tuple[str, ...]
    fail_under: float | None
    fail_on_probe_error: bool
    fail_on_unprobeable: bool
    base_dir: Path | None
    targets: _ReportTargets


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


def _parse_prefixed_path(
    spec: str,
    targets_by_prefix: tuple[tuple[str, list[Path]], ...],
) -> bool:
    for prefix, dest in targets_by_prefix:
        if spec.startswith(prefix):
            path_text = spec.removeprefix(prefix).strip()
            if not path_text:
                raise pytest.UsageError(
                    f"--pgdorm-sql-cov-report='{prefix}<path>' requires a non-empty file path."
                )
            dest.append(Path(path_text))
            return True
    return False


def _parse_report_specs(specs: Sequence[str], *, enabled: bool) -> _ReportTargets:
    show_term = False
    show_missing = False
    json_paths: list[Path] = []
    lcov_paths: list[Path] = []
    cobertura_paths: list[Path] = []
    codequality_paths: list[Path] = []
    targets_by_prefix = (
        ("json:", json_paths),
        ("lcov:", lcov_paths),
        ("cobertura:", cobertura_paths),
        ("codequality:", codequality_paths),
    )
    for raw in specs:
        spec = raw.strip()
        if spec == "term":
            show_term = True
        elif spec == "term-missing":
            show_term = True
            show_missing = True
        elif not _parse_prefixed_path(spec, targets_by_prefix):
            raise pytest.UsageError(
                f"Invalid --pgdorm-sql-cov-report spec: {raw!r}. "
                "Expected 'term', 'term-missing', 'json:<path>', 'lcov:<path>', "
                "'cobertura:<path>', or 'codequality:<path>'."
            )
    if enabled and not specs:
        show_term = True
        show_missing = True
    return _ReportTargets(
        show_term=show_term,
        show_missing=show_missing,
        json_paths=tuple(json_paths),
        lcov_paths=tuple(lcov_paths),
        cobertura_paths=tuple(cobertura_paths),
        codequality_paths=tuple(codequality_paths),
    )


def _parse_cli_options(config: pytest.Config) -> _CliOptions:
    flag_cov = bool(config.getoption("--pgdorm-sql-cov"))
    raw_sources: list[str] = list(config.getoption("--pgdorm-sql-cov-source") or ())
    sources = tuple(s.strip() for s in raw_sources if s.strip())
    fail_under = _parse_fail_under(config.getoption("--pgdorm-sql-cov-fail-under"))
    fail_on_probe_error = bool(config.getoption("--pgdorm-sql-cov-fail-on-probe-error"))
    fail_on_unprobeable = bool(config.getoption("--pgdorm-sql-cov-fail-on-unprobeable"))
    raw_base_dir: object = config.getoption("--pgdorm-sql-cov-base-dir")
    base_dir = Path(str(raw_base_dir)) if raw_base_dir is not None else None
    raw_reports: list[str] = list(config.getoption("--pgdorm-sql-cov-report") or ())
    enabled = (
        flag_cov
        or fail_under is not None
        or bool(sources)
        or fail_on_probe_error
        or fail_on_unprobeable
    )
    targets = _parse_report_specs(raw_reports, enabled=enabled)
    return _CliOptions(
        enabled=enabled,
        sources=sources,
        fail_under=fail_under,
        fail_on_probe_error=fail_on_probe_error,
        fail_on_unprobeable=fail_on_unprobeable,
        base_dir=base_dir,
        targets=targets,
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


def _evaluate_failures(
    report: SqlCoverageReport,
    options: _CliOptions,
    incomplete_workers: Sequence[str],
) -> str | None:
    if incomplete_workers:
        details = "; ".join(incomplete_workers)
        return f"Incomplete xdist SQL coverage workers ({len(incomplete_workers)}): {details}"
    if options.fail_on_probe_error and report.probe_error_queries:
        return (
            f"SQL coverage observed {len(report.probe_error_queries)} query(ies) with "
            "probe errors (--pgdorm-sql-cov-fail-on-probe-error)."
        )
    if options.fail_on_unprobeable and report.unacknowledged_unprobeable_queries:
        unack = report.unacknowledged_unprobeable_queries
        return (
            f"SQL coverage observed {len(unack)} unacknowledged unprobeable query(ies) "
            "(--pgdorm-sql-cov-fail-on-unprobeable); refactor to the coverage-verifiable arm "
            "or call .allow_unprobeable(reason=...)."
        )
    return _evaluate_fail_under(report, options.fail_under)


def _write_report_files(paths: tuple[Path, ...], content: str) -> None:
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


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
            "'lcov:<path>', 'cobertura:<path>', or 'codequality:<path>'."
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    options = _parse_cli_options(config)
    if not options.enabled:
        return
    recorder = SqlCoverageRecorder(sources=options.sources)
    recorder.install_session()
    is_worker = hasattr(config, "workerinput")
    config.stash[_STATE_KEY] = _PluginState(options, recorder, is_worker=is_worker)


def _worker_id(node: object) -> str:
    gateway: object = getattr(node, "gateway", None)
    return str(getattr(gateway, "id", "unknown"))


def _ingest_worker_payload(state: _PluginState, worker_id: str, payload: object) -> None:
    if not isinstance(payload, Mapping):
        state.incomplete_workers.append(
            f"{worker_id}: malformed SQL coverage payload ({type(payload).__name__})"
        )
        return
    try:
        state.worker_reports.append(SqlCoverageReport.from_payload(payload))
    except (ValueError, TypeError) as exc:
        state.incomplete_workers.append(f"{worker_id}: invalid SQL coverage payload ({exc})")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if not isinstance(config, pytest.Config):
        return
    state = config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    worker_id = _worker_id(node)
    workeroutput: object = getattr(node, "workeroutput", None)
    if isinstance(workeroutput, Mapping) and _XDIST_PAYLOAD_KEY in workeroutput:
        _ingest_worker_payload(state, worker_id, workeroutput[_XDIST_PAYLOAD_KEY])
    if error is not None:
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

    targets = state.options.targets
    base_dir = state.options.base_dir
    if targets.json_paths:
        _write_report_files(targets.json_paths, merged.to_json())
    if targets.lcov_paths:
        _write_report_files(targets.lcov_paths, merged.to_lcov(base_dir=base_dir))
    if targets.cobertura_paths:
        _write_report_files(targets.cobertura_paths, merged.to_cobertura(base_dir=base_dir))
    if targets.codequality_paths:
        _write_report_files(targets.codequality_paths, merged.to_codequality(base_dir=base_dir))

    failure = _evaluate_failures(merged, state.options, state.incomplete_workers)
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
    if state.options.targets.show_term:
        terminalreporter.section("pgdorm SQL branch coverage", sep="-")
        terminalreporter.write_line(
            state.final_report.format_term(
                show_missing=state.options.targets.show_missing,
                base_dir=state.options.base_dir,
            )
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
