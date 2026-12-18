"""Pytest plugin (`pytest11` entry point) for structural SQL AST branch coverage."""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from _pgdorm_pytest import pytest_addoption as _register_options
from pgdorm.typing import (
    SqlCoverageDiff,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlReportTargets,
)

_XDIST_PAYLOAD_KEY = "pgdorm_sql_cov"


@dataclass(frozen=True, kw_only=True, slots=True)
class _CliOptions:
    enabled: bool
    sources: tuple[str, ...]
    omit: tuple[str, ...] = ()
    fail_under: float | None
    fail_on_probe_error: bool
    fail_on_unprobeable: bool
    fail_on_stale_ack: bool = False
    baseline_path: Path | None
    fail_on_regression: bool
    base_dir: Path | None
    targets: SqlReportTargets
    strict: bool = False
    exact_counts: bool = False


class _PluginState:
    __slots__ = (
        "baseline_report",
        "diff_report",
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
        baseline_report: SqlCoverageReport | None = None,
    ) -> None:
        self.options = options
        self.recorder = recorder
        self.is_worker = is_worker
        self.baseline_report = baseline_report
        self.worker_reports: list[SqlCoverageReport] = []
        self.incomplete_workers: list[str] = []
        self.final_report: SqlCoverageReport | None = None
        self.diff_report: SqlCoverageDiff | None = None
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


def _parse_report_specs(specs: Sequence[str], *, enabled: bool) -> SqlReportTargets:
    try:
        return SqlReportTargets.parse(specs, default_term_missing=enabled)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def _load_baseline_report(path: Path | None) -> SqlCoverageReport | None:
    if path is None:
        return None
    try:
        return SqlCoverageReport.from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise pytest.UsageError(f"Failed to load --pgdorm-sql-cov-baseline {path}: {exc}") from exc


def _parse_cli_options(config: pytest.Config) -> _CliOptions:
    flag_cov = bool(config.getoption("--pgdorm-sql-cov"))
    raw_sources: list[str] = list(config.getoption("--pgdorm-sql-cov-source") or ())
    sources = tuple(s.strip() for s in raw_sources if s.strip())
    raw_omit: list[str] = list(config.getoption("--pgdorm-sql-cov-omit") or ())
    omit = tuple(s.strip() for s in raw_omit if s.strip())
    fail_under = _parse_fail_under(config.getoption("--pgdorm-sql-cov-fail-under"))
    fail_on_probe_error = bool(config.getoption("--pgdorm-sql-cov-fail-on-probe-error"))
    fail_on_unprobeable = bool(config.getoption("--pgdorm-sql-cov-fail-on-unprobeable"))
    fail_on_stale_ack = bool(config.getoption("--pgdorm-sql-cov-fail-on-stale-ack"))
    raw_baseline: object = config.getoption("--pgdorm-sql-cov-baseline")
    baseline_path = Path(str(raw_baseline)) if raw_baseline is not None else None
    fail_on_regression = bool(config.getoption("--pgdorm-sql-cov-fail-on-regression"))
    if fail_on_regression and baseline_path is None:
        raise pytest.UsageError(
            "--pgdorm-sql-cov-fail-on-regression requires --pgdorm-sql-cov-baseline=<path>."
        )
    raw_base_dir: object = config.getoption("--pgdorm-sql-cov-base-dir")
    base_dir = Path(str(raw_base_dir)) if raw_base_dir is not None else None
    raw_reports: list[str] = list(config.getoption("--pgdorm-sql-cov-report") or ())
    strict = bool(config.getoption("--pgdorm-sql-cov-strict"))
    exact_counts = bool(config.getoption("--pgdorm-sql-cov-exact-counts"))
    enabled = (
        flag_cov
        or fail_under is not None
        or bool(sources)
        or bool(omit)
        or fail_on_probe_error
        or fail_on_unprobeable
        or fail_on_stale_ack
        or baseline_path is not None
        or fail_on_regression
        or bool(raw_reports)
        or strict
        or exact_counts
    )
    targets = _parse_report_specs(raw_reports, enabled=enabled)
    return _CliOptions(
        enabled=enabled,
        sources=sources,
        omit=omit,
        fail_under=fail_under,
        fail_on_probe_error=fail_on_probe_error,
        fail_on_unprobeable=fail_on_unprobeable,
        fail_on_stale_ack=fail_on_stale_ack,
        baseline_path=baseline_path,
        fail_on_regression=fail_on_regression,
        base_dir=base_dir,
        targets=targets,
        strict=strict,
        exact_counts=exact_counts,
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


def _evaluate_regression(
    diff: SqlCoverageDiff | None,
    *,
    fail_on_regression: bool,
) -> str | None:
    if not fail_on_regression or diff is None or not diff.has_regressions:
        return None
    parts: list[str] = []
    if diff.regressed:
        parts.append(f"{len(diff.regressed)} regressed branch(es)")
    if diff.new_unprobeable:
        parts.append(f"{len(diff.new_unprobeable)} new unprobeable query(ies)")
    if diff.new_probe_errors:
        parts.append(f"{len(diff.new_probe_errors)} new probe error(s)")
    if diff.delta_pct < 0.0:
        parts.append(
            f"coverage dropped {diff.baseline_pct:.1f}% -> {diff.current_pct:.1f}% "
            f"({diff.delta_pct:.1f} pp)"
        )
    return (
        f"SQL coverage regression vs baseline ({', '.join(parts)}) "
        "(--pgdorm-sql-cov-fail-on-regression)."
    )


def _evaluate_failures(
    report: SqlCoverageReport,
    options: _CliOptions,
    incomplete_workers: Sequence[str],
    *,
    diff: SqlCoverageDiff | None = None,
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
    if options.fail_on_stale_ack and report.stale_unprobeable_acks:
        stale = report.stale_unprobeable_acks
        return (
            f"SQL coverage observed {len(stale)} stale .allow_unprobeable(...) "
            "acknowledgment(s) on now-probeable query(ies) "
            "(--pgdorm-sql-cov-fail-on-stale-ack)."
        )
    regression = _evaluate_regression(diff, fail_on_regression=options.fail_on_regression)
    if regression is not None:
        return regression
    return _evaluate_fail_under(report, options.fail_under)


def _store_worker_payload(config: pytest.Config, report: SqlCoverageReport) -> None:
    workeroutput: object = getattr(config, "workeroutput", None)
    if isinstance(workeroutput, dict):
        workeroutput[_XDIST_PAYLOAD_KEY] = report.to_payload()


def pytest_addoption(parser: pytest.Parser) -> None:
    _register_options(parser)


def pytest_configure(config: pytest.Config) -> None:
    options = _parse_cli_options(config)
    if not options.enabled:
        return
    is_worker = hasattr(config, "workerinput")
    baseline = None if is_worker else _load_baseline_report(options.baseline_path)
    recorder = SqlCoverageRecorder(
        sources=options.sources,
        omit=options.omit,
        capture_probe_sql=options.targets.needs_probe_sql,
        root=options.base_dir,
        strict=options.strict,
        include_unexecuted_prepared=bool(options.sources),
        exact_counts=options.exact_counts,
    )
    recorder.install_session()
    config.stash[_STATE_KEY] = _PluginState(
        options, recorder, is_worker=is_worker, baseline_report=baseline
    )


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
    diff = merged.diff(state.baseline_report) if state.baseline_report is not None else None
    state.diff_report = diff

    state.options.targets.write_files(merged, base_dir=state.options.base_dir)

    failure = _evaluate_failures(merged, state.options, state.incomplete_workers, diff=diff)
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
    if state.diff_report is not None:
        terminalreporter.section("pgdorm SQL coverage diff", sep="-")
        terminalreporter.write_line(state.diff_report.format_term(base_dir=state.options.base_dir))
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


def _marker_str_seq(raw: object, *, name: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, Sequence):
        return tuple(str(x) for x in raw)
    raise pytest.UsageError(f"@pytest.mark.sql_cov({name}=...) expects a sequence of str.")


@dataclass(frozen=True, kw_only=True, slots=True)
class _RecorderSpec:
    sources: tuple[str, ...] = ()
    omit: tuple[str, ...] = ()
    capture_probe_sql: bool = False
    root: Path | str | None = None
    strict: bool = False
    exact_counts: bool = False
    include_internal: bool = False
    include_unexecuted_prepared: bool = False


_MARKER_BOOL_KEYS = frozenset(
    {
        "capture_probe_sql",
        "strict",
        "exact_counts",
        "include_internal",
        "include_unexecuted_prepared",
    }
)
_MARKER_VALID_KEYS = _MARKER_BOOL_KEYS | {"sources", "omit", "root"}


_MISSING = object()


def _marker_bool(kw: Mapping[str, object], key: str, default: bool) -> bool:
    raw = kw.get(key, _MISSING)
    return default if raw is _MISSING else bool(raw)


def _marker_seq(kw: Mapping[str, object], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = kw.get(key, _MISSING)
    return default if raw is _MISSING else _marker_str_seq(raw, name=key)


def _marker_root(kw: Mapping[str, object], default: Path | str | None) -> Path | str | None:
    raw = kw.get("root", _MISSING)
    if raw is _MISSING:
        return default
    if raw is not None and not isinstance(raw, (Path, str)):
        raise pytest.UsageError("@pytest.mark.sql_cov(root=...) expects a Path, str, or None.")
    return raw


def _apply_marker_overrides(spec: _RecorderSpec, kw: Mapping[str, object]) -> _RecorderSpec:
    unknown = sorted(set(kw) - _MARKER_VALID_KEYS)
    if unknown:
        raise pytest.UsageError(
            f"@pytest.mark.sql_cov got unknown keyword argument(s): {', '.join(unknown)}."
        )
    return _RecorderSpec(
        sources=_marker_seq(kw, "sources", spec.sources),
        omit=_marker_seq(kw, "omit", spec.omit),
        capture_probe_sql=_marker_bool(kw, "capture_probe_sql", spec.capture_probe_sql),
        root=_marker_root(kw, spec.root),
        strict=_marker_bool(kw, "strict", spec.strict),
        exact_counts=_marker_bool(kw, "exact_counts", spec.exact_counts),
        include_internal=_marker_bool(kw, "include_internal", spec.include_internal),
        include_unexecuted_prepared=_marker_bool(
            kw, "include_unexecuted_prepared", spec.include_unexecuted_prepared
        ),
    )


def make_sql_cov_recorder(request: pytest.FixtureRequest | None = None) -> SqlCoverageRecorder:
    """Build a per-test `SqlCoverageRecorder` inheriting session config (excluding sources)."""
    spec = _RecorderSpec()
    if request is not None:
        state = request.config.stash.get(_STATE_KEY, None)
        if state is not None:
            spec = _RecorderSpec(
                omit=state.options.omit,
                capture_probe_sql=state.options.targets.needs_probe_sql,
                root=state.options.base_dir,
                strict=state.options.strict,
                exact_counts=state.options.exact_counts,
            )
        marker = request.node.get_closest_marker("sql_cov")
        if marker is not None:
            spec = _apply_marker_overrides(spec, marker.kwargs)

    return SqlCoverageRecorder(
        sources=spec.sources,
        omit=spec.omit,
        include_internal=spec.include_internal,
        capture_probe_sql=spec.capture_probe_sql,
        root=spec.root,
        strict=spec.strict,
        include_unexecuted_prepared=spec.include_unexecuted_prepared,
        exact_counts=spec.exact_counts,
    )


def sql_cov_impl(
    request: pytest.FixtureRequest | None = None,
) -> Iterator[SqlCoverageRecorder]:
    """Shared implementation behind the `sql_cov` pytest fixture."""
    recorder = make_sql_cov_recorder(request)
    with recorder:
        yield recorder


@pytest.fixture
def sql_cov(request: pytest.FixtureRequest | None = None) -> Iterator[SqlCoverageRecorder]:
    """Function-scoped recorder yielding structural SQL branch coverage for one test."""
    yield from sql_cov_impl(request)
