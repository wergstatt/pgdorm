"""Implementation backing `pgdorm_wirecov._pytest_plugin` (loaded lazily for `--wirecov`)."""

import asyncio
import math
import os
import threading
from collections.abc import Coroutine, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import pytest

from pgdorm.typing import SqlCoverageDiff, SqlCoverageReport, SqlReportTargets
from pgdorm_wirecov._annotate import CallsiteAnnotator, parse_annotate_mode
from pgdorm_wirecov._cli import build_child_env
from pgdorm_wirecov._proxy import SqlCoverageProxy

_XDIST_PAYLOAD_KEY = "pgdorm_wirecov"
_T = TypeVar("_T")


@dataclass(frozen=True, kw_only=True, slots=True)
class _WirecovCliOptions:
    enabled: bool
    dsn: str | None
    dsn_envs: tuple[str, ...]
    fail_under: float | None
    fail_on_probe_error: bool
    fail_on_unprobeable: bool
    baseline_path: Path | None
    fail_on_regression: bool
    base_dir: Path | None
    include_pg_catalog: bool
    annotate_drivers: tuple[str, ...]
    targets: SqlReportTargets


class _BackgroundLoop:
    """Dedicated daemon event-loop thread so sync and async pytest suites share one proxy safely."""

    __slots__ = ("_loop", "_ready", "_thread")

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pgdorm-wirecov-loop", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.close()

    def submit(self, coro: Coroutine[object, object, _T], *, timeout: float = 30.0) -> _T:
        if self._loop is None:
            raise RuntimeError("pgdorm-wirecov background event loop failed to start.")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)


class _WirecovState:
    __slots__ = (
        "annotator",
        "baseline_report",
        "diff_report",
        "extra_reports",
        "failure_reason",
        "final_report",
        "incomplete_workers",
        "is_worker",
        "loop",
        "options",
        "saved_env",
        "session_proxy",
        "stopped",
        "worker_reports",
    )

    def __init__(
        self,
        options: _WirecovCliOptions,
        *,
        is_worker: bool,
        baseline_report: SqlCoverageReport | None = None,
    ) -> None:
        self.options = options
        self.is_worker = is_worker
        self.baseline_report = baseline_report
        self.loop: _BackgroundLoop | None = None
        self.session_proxy: SqlCoverageProxy | None = None
        self.annotator: CallsiteAnnotator | None = None
        self.saved_env: dict[str, str | None] = {}
        self.extra_reports: list[SqlCoverageReport] = []
        self.worker_reports: list[SqlCoverageReport] = []
        self.incomplete_workers: list[str] = []
        self.final_report: SqlCoverageReport | None = None
        self.diff_report: SqlCoverageDiff | None = None
        self.failure_reason: str | None = None
        self.stopped = False

    def ensure_loop(self) -> _BackgroundLoop:
        if self.loop is None:
            self.loop = _BackgroundLoop()
        return self.loop

    def start_proxy(self, upstream_dsn: str) -> SqlCoverageProxy:
        proxy = SqlCoverageProxy(
            upstream_dsn,
            include_pg_catalog=self.options.include_pg_catalog,
            capture_probe_sql=self.options.targets.needs_probe_sql,
            root=self.options.base_dir,
        )
        self.ensure_loop().submit(proxy.start())
        return proxy

    def stop_proxy(self, proxy: SqlCoverageProxy) -> SqlCoverageReport:
        report = proxy.report()
        if self.loop is not None:
            self.loop.submit(proxy.close())
        return report

    def apply_env(self, upstream_dsn: str, proxy: SqlCoverageProxy) -> None:
        new_env = build_child_env(
            upstream_dsn,
            proxy.listen_host,
            proxy.listen_port,
            proxy.dsn,
            self.options.dsn_envs,
        )
        tracked_keys = {
            "PGHOST",
            "PGPORT",
            "PGSSLMODE",
            "PGUSER",
            "PGPASSWORD",
            "PGDATABASE",
            "PGHOSTADDR",
            "PGCHANNELBINDING",
            "PGSSLNEGOTIATION",
            "PGSSLROOTCERT",
            "PGSSLCERT",
            "PGSSLKEY",
            *self.options.dsn_envs,
        }
        for key in tracked_keys:
            if key not in self.saved_env:
                self.saved_env[key] = os.environ.get(key)
            if key in new_env:
                os.environ[key] = new_env[key]
            else:
                os.environ.pop(key, None)

    def restore_env(self) -> None:
        for key, prev in self.saved_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        self.saved_env.clear()

    def teardown(self) -> SqlCoverageReport:
        if self.stopped:
            return self.final_report or SqlCoverageReport()
        self.stopped = True
        reports = list(self.extra_reports)
        try:
            if self.session_proxy is not None:
                reports.append(self.stop_proxy(self.session_proxy))
                self.session_proxy = None
        finally:
            self.restore_env()
            if self.annotator is not None:
                self.annotator.uninstall()
                self.annotator = None
            if self.loop is not None:
                self.loop.close()
                self.loop = None
        merged = SqlCoverageReport()
        for rep in reports:
            merged = merged.merge(rep)
        return merged


_STATE_KEY = pytest.StashKey[_WirecovState]()


def _parse_fail_under(raw: object) -> float | None:
    if raw is None:
        return None
    value = float(str(raw))
    if math.isnan(value) or value < 0.0 or value > 100.0:
        raise pytest.UsageError(f"--wirecov-fail-under must be between 0 and 100 (got {value!r}).")
    return value


def _load_baseline(path: Path | None) -> SqlCoverageReport | None:
    if path is None:
        return None
    try:
        return SqlCoverageReport.from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise pytest.UsageError(f"Failed to load --wirecov-baseline {path}: {exc}") from exc


def _parse_annotate(raw: str, *, enabled: bool) -> tuple[str, ...]:
    if not enabled:
        return ()
    try:
        return parse_annotate_mode(raw)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def _parse_report_targets(specs: Sequence[str], *, enabled: bool) -> SqlReportTargets:
    try:
        return SqlReportTargets.parse(specs, default_term_missing=enabled)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def _parse_cli_options(config: pytest.Config, *, enabled: bool) -> _WirecovCliOptions:
    raw_dsn = config.getoption("--wirecov-dsn")
    dsn = str(raw_dsn) if raw_dsn else (os.environ.get("DATABASE_URL") or None)
    raw_envs: list[str] = list(config.getoption("--wirecov-dsn-env") or ())
    dsn_envs = tuple(e.strip() for e in raw_envs if e.strip()) or ("DATABASE_URL",)
    fail_under = _parse_fail_under(config.getoption("--wirecov-fail-under"))
    raw_baseline = config.getoption("--wirecov-baseline")
    baseline_path = Path(str(raw_baseline)) if raw_baseline is not None else None
    fail_on_regression = bool(config.getoption("--wirecov-fail-on-regression"))
    if fail_on_regression and baseline_path is None:
        raise pytest.UsageError("--wirecov-fail-on-regression requires --wirecov-baseline=<path>.")
    raw_base_dir = config.getoption("--wirecov-base-dir")
    base_dir = Path(str(raw_base_dir)) if raw_base_dir is not None else None
    annotate_drivers = _parse_annotate(
        str(config.getoption("--wirecov-annotate") or "auto"), enabled=enabled
    )
    targets = _parse_report_targets(
        list(config.getoption("--wirecov-report") or ()), enabled=enabled
    )
    return _WirecovCliOptions(
        enabled=enabled,
        dsn=dsn,
        dsn_envs=dsn_envs,
        fail_under=fail_under,
        fail_on_probe_error=bool(config.getoption("--wirecov-fail-on-probe-error")),
        fail_on_unprobeable=bool(config.getoption("--wirecov-fail-on-unprobeable")),
        baseline_path=baseline_path,
        fail_on_regression=fail_on_regression,
        base_dir=base_dir,
        include_pg_catalog=bool(config.getoption("--wirecov-include-pg-catalog")),
        annotate_drivers=annotate_drivers,
        targets=targets,
    )


def _evaluate_fail_under(report: SqlCoverageReport, threshold: float | None) -> str | None:
    if threshold is None:
        return None
    if threshold > 0.0 and report.total_branches == 0:
        return (
            f"Required wire SQL branch coverage >= {threshold:.1f}%, "
            "but 0 coverable SQL branches were observed."
        )
    if report.total_branches > 0 and report.coverage_pct < threshold:
        return (
            f"Wire SQL branch coverage {report.coverage_pct:.2f}% "
            f"({report.covered_branches}/{report.total_branches}) "
            f"is below --wirecov-fail-under={threshold:.1f}%."
        )
    return None


def _evaluate_failures(
    report: SqlCoverageReport,
    options: _WirecovCliOptions,
    incomplete_workers: Sequence[str],
    *,
    diff: SqlCoverageDiff | None = None,
) -> str | None:
    if incomplete_workers:
        details = "; ".join(incomplete_workers)
        return f"Incomplete xdist wirecov workers ({len(incomplete_workers)}): {details}"
    if options.fail_on_probe_error and report.probe_error_queries:
        return (
            f"Wire SQL coverage observed {len(report.probe_error_queries)} query(ies) with "
            "probe errors (--wirecov-fail-on-probe-error)."
        )
    if options.fail_on_unprobeable and report.unacknowledged_unprobeable_queries:
        unack = report.unacknowledged_unprobeable_queries
        return (
            f"Wire SQL coverage observed {len(unack)} unprobeable query(ies) "
            "(--wirecov-fail-on-unprobeable)."
        )
    if options.fail_on_regression and diff is not None and diff.has_regressions:
        return (
            f"Wire SQL coverage regression vs baseline "
            f"({diff.baseline_pct:.1f}% -> {diff.current_pct:.1f}%, "
            f"{len(diff.regressed)} regressed branch(es)) (--wirecov-fail-on-regression)."
        )
    return _evaluate_fail_under(report, options.fail_under)


def configure(config: pytest.Config) -> None:
    options = _parse_cli_options(config, enabled=True)
    is_worker = hasattr(config, "workerinput")
    baseline = None if is_worker else _load_baseline(options.baseline_path)
    state = _WirecovState(options, is_worker=is_worker, baseline_report=baseline)
    if options.annotate_drivers:
        annotator = CallsiteAnnotator(options.annotate_drivers, base_dir=options.base_dir)
        annotator.install()
        state.annotator = annotator
    if options.dsn is not None:
        try:
            proxy = state.start_proxy(options.dsn)
        except Exception:
            state.teardown()
            raise
        state.session_proxy = proxy
        state.apply_env(options.dsn, proxy)
    config.stash[_STATE_KEY] = state


def _ingest_worker_payload(state: _WirecovState, worker_id: str, payload: object) -> None:
    if not isinstance(payload, Mapping):
        state.incomplete_workers.append(
            f"{worker_id}: malformed wirecov payload ({type(payload).__name__})"
        )
        return
    try:
        state.worker_reports.append(SqlCoverageReport.from_payload(payload))
    except (ValueError, TypeError) as exc:
        state.incomplete_workers.append(f"{worker_id}: invalid wirecov payload ({exc})")


def testnodedown(node: object, error: object) -> None:
    config: object = getattr(node, "config", None)
    if not isinstance(config, pytest.Config):
        return
    state = config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    gateway: object = getattr(node, "gateway", None)
    worker_id = str(getattr(gateway, "id", "unknown"))
    workeroutput: object = getattr(node, "workeroutput", None)
    if isinstance(workeroutput, Mapping) and _XDIST_PAYLOAD_KEY in workeroutput:
        _ingest_worker_payload(state, worker_id, workeroutput[_XDIST_PAYLOAD_KEY])
    if error is not None:
        state.incomplete_workers.append(f"{worker_id}: {error}")


def sessionfinish(session: pytest.Session) -> None:
    state = session.config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    local_report = state.teardown()
    if state.is_worker:
        workeroutput: object = getattr(session.config, "workeroutput", None)
        if isinstance(workeroutput, dict):
            workeroutput[_XDIST_PAYLOAD_KEY] = local_report.to_payload()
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


def terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    state = config.stash.get(_STATE_KEY, None)
    if state is None or state.is_worker or state.final_report is None:
        return
    if state.options.targets.show_term:
        terminalreporter.section("pgdorm-wirecov SQL branch coverage", sep="-")
        terminalreporter.write_line(
            state.final_report.format_term(
                show_missing=state.options.targets.show_missing,
                base_dir=state.options.base_dir,
            )
        )
    if state.diff_report is not None:
        terminalreporter.section("pgdorm-wirecov SQL coverage diff", sep="-")
        terminalreporter.write_line(state.diff_report.format_term(base_dir=state.options.base_dir))
    for warning in state.incomplete_workers:
        terminalreporter.write_line(
            f"WARNING: incomplete xdist wirecov worker ({warning})",
            yellow=True,
        )
    if state.failure_reason is not None:
        terminalreporter.write_line(f"FAIL: {state.failure_reason}", red=True, bold=True)


def unconfigure(config: pytest.Config) -> None:
    state = config.stash.get(_STATE_KEY, None)
    if state is not None:
        state.teardown()


def resolve_wirecov_dsn(config: pytest.Config) -> str:
    state = config.stash.get(_STATE_KEY, None)
    if state is not None and state.session_proxy is not None:
        return state.session_proxy.dsn
    raw_dsn = config.getoption("--wirecov-dsn")
    fallback = str(raw_dsn) if raw_dsn else (os.environ.get("DATABASE_URL") or None)
    if fallback is None:
        raise pytest.UsageError(
            "wirecov_dsn requires --wirecov-dsn=<DSN> or DATABASE_URL "
            "(or use the wirecov_proxy(dsn) context manager fixture for dynamic testcontainers)."
        )
    return fallback


@contextmanager
def open_wirecov_proxy(config: pytest.Config, upstream_dsn: str) -> Generator[str]:
    state = config.stash.get(_STATE_KEY, None)
    if state is None:
        yield upstream_dsn
        return
    proxy = state.start_proxy(upstream_dsn)
    try:
        yield proxy.dsn
    finally:
        state.extra_reports.append(state.stop_proxy(proxy))
