"""Pytest plugin (`pytest11` entry point) for structural SQL AST branch coverage."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from _pgdorm_pytest import pytest_addoption as _register_options
from pgdorm.testing._pytest_options import (
    _CliOptions,
    _evaluate_failures,
    _evaluate_regression,
    _load_baseline_report,
    _parse_cli_options,
)
from pgdorm.typing import (
    SqlCoverageDiff,
    SqlCoverageRecorder,
    SqlCoverageReport,
)

_XDIST_PAYLOAD_KEY = "pgdorm_sql_cov"
_ = _evaluate_regression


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
