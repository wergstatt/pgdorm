"""Pytest plugin implementation for structural SQL AST branch coverage and xdist merging."""

import importlib
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from pgdorm.typing import (
    SqlCoverageConfig,
    SqlCoverageDiff,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlReportTargets,
)

_XDIST_KEY = "pgdorm_sql_cov"
_VALID_MARKER_KEYS = frozenset(
    {
        "sources",
        "omit",
        "root",
        "capture_probe_sql",
        "strict",
        "exact_counts",
        "include_internal",
        "include_unexecuted_prepared",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _GateOptions:
    fail_under: float | None
    fail_on_probe_error: bool
    fail_on_unprobeable: bool
    fail_on_stale_ack: bool
    baseline: SqlCoverageReport | None
    fail_on_regression: bool
    strict: bool
    exact_counts: bool
    omit: tuple[str, ...]


class _PluginState:
    __slots__ = (
        "base_dir",
        "baseline",
        "exact_counts",
        "fail_on_probe_error",
        "fail_on_regression",
        "fail_on_stale_ack",
        "fail_on_unprobeable",
        "fail_under",
        "failure_lines",
        "final_diff",
        "final_report",
        "incomplete_workers",
        "is_worker",
        "omit",
        "recorder",
        "strict",
        "targets",
        "worker_reports",
    )

    def __init__(
        self,
        *,
        recorder: SqlCoverageRecorder,
        targets: SqlReportTargets,
        is_worker: bool,
        base_dir: Path | None,
        gates: _GateOptions,
    ) -> None:
        self.recorder = recorder
        self.targets = targets
        self.is_worker = is_worker
        self.fail_under = gates.fail_under
        self.fail_on_probe_error = gates.fail_on_probe_error
        self.fail_on_unprobeable = gates.fail_on_unprobeable
        self.fail_on_stale_ack = gates.fail_on_stale_ack
        self.baseline = gates.baseline
        self.fail_on_regression = gates.fail_on_regression
        self.base_dir = base_dir
        self.strict = gates.strict
        self.exact_counts = gates.exact_counts
        self.omit = gates.omit
        self.worker_reports: list[SqlCoverageReport] = []
        self.incomplete_workers: list[str] = []
        self.final_report: SqlCoverageReport | None = None
        self.final_diff: SqlCoverageDiff | None = None
        self.failure_lines: list[str] = []


_STATE_KEY: pytest.StashKey[_PluginState] = pytest.StashKey()


def pytest_addoption(parser: pytest.Parser) -> None:
    importlib.import_module("_pgdorm_pytest").pytest_addoption(parser)


def _is_enabled(config: pytest.Config) -> bool:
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


def _load_baseline(path_str: str | None, *, fail_on_regression: bool) -> SqlCoverageReport | None:
    if fail_on_regression and not path_str:
        raise pytest.UsageError(
            "--pgdorm-sql-cov-fail-on-regression requires --pgdorm-sql-cov-baseline=<path>."
        )
    if not path_str:
        return None
    try:
        text = Path(path_str).read_text(encoding="utf-8")
        return SqlCoverageReport.from_json(text)
    except (OSError, ValueError, TypeError) as exc:
        raise pytest.UsageError(
            f"Failed to load --pgdorm-sql-cov-baseline={path_str!r}: {exc}"
        ) from exc


def pytest_configure(config: pytest.Config) -> None:
    if not _is_enabled(config):
        return
    opt = config.option
    fail_under: float | None = getattr(opt, "pgdorm_sql_cov_fail_under", None)
    if fail_under is not None and (
        not math.isfinite(fail_under) or not (0.0 <= fail_under <= 100.0)
    ):
        raise pytest.UsageError(
            f"--pgdorm-sql-cov-fail-under must be between 0.0 and 100.0, got {fail_under}"
        )
    raw_reports: list[str] = list(getattr(opt, "pgdorm_sql_cov_report", None) or ())
    try:
        targets = SqlReportTargets.parse(raw_reports, default_term_missing=True)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc

    fail_on_regression = bool(getattr(opt, "pgdorm_sql_cov_fail_on_regression", False))
    baseline = _load_baseline(
        getattr(opt, "pgdorm_sql_cov_baseline", None),
        fail_on_regression=fail_on_regression,
    )
    raw_base_dir = getattr(opt, "pgdorm_sql_cov_base_dir", None)
    base_dir = Path(raw_base_dir).resolve() if raw_base_dir else None
    sources = tuple(getattr(opt, "pgdorm_sql_cov_source", None) or ())
    omit = tuple(getattr(opt, "pgdorm_sql_cov_omit", None) or ())
    strict = bool(getattr(opt, "pgdorm_sql_cov_strict", False))
    exact_counts = bool(getattr(opt, "pgdorm_sql_cov_exact_counts", False))
    is_worker = hasattr(config, "workerinput")

    recorder = SqlCoverageRecorder(
        SqlCoverageConfig(
            sources=sources,
            omit=omit,
            capture_probe_sql=targets.needs_probe_sql,
            root=base_dir,
            strict=strict,
            exact_counts=exact_counts,
        )
    )
    recorder.install_session()
    state = _PluginState(
        recorder=recorder,
        targets=targets,
        is_worker=is_worker,
        base_dir=base_dir,
        gates=_GateOptions(
            fail_under=fail_under,
            fail_on_probe_error=bool(getattr(opt, "pgdorm_sql_cov_fail_on_probe_error", False)),
            fail_on_unprobeable=bool(getattr(opt, "pgdorm_sql_cov_fail_on_unprobeable", False)),
            fail_on_stale_ack=bool(getattr(opt, "pgdorm_sql_cov_fail_on_stale_ack", False)),
            baseline=baseline,
            fail_on_regression=fail_on_regression,
            strict=strict,
            exact_counts=exact_counts,
            omit=omit,
        ),
    )
    config.stash[_STATE_KEY] = state


def pytest_testnodedown(node: object, error: object) -> None:
    cfg = getattr(node, "config", None)
    if not isinstance(cfg, pytest.Config):
        return
    state: _PluginState | None = cfg.stash.get(_STATE_KEY, None)
    if state is None:
        return
    gw = getattr(node, "gateway", None)
    worker_id = str(getattr(gw, "id", "unknown"))
    if error is not None:
        state.incomplete_workers.append(f"{worker_id}: {error}")
        return
    workeroutput = getattr(node, "workeroutput", None)
    if not isinstance(workeroutput, Mapping) or _XDIST_KEY not in workeroutput:
        return
    payload = workeroutput.get(_XDIST_KEY)
    if not isinstance(payload, Mapping):
        state.incomplete_workers.append(
            f"{worker_id}: malformed SQL coverage payload ({type(payload).__name__})"
        )
        return
    try:
        state.worker_reports.append(SqlCoverageReport.from_payload(payload))
    except (ValueError, TypeError) as exc:
        state.incomplete_workers.append(f"{worker_id}: invalid SQL coverage payload ({exc})")


def _evaluate_regression(diff: SqlCoverageDiff, *, fail_on_regression: bool) -> str | None:
    if not fail_on_regression or not diff.has_regressions:
        return None
    causes: list[str] = []
    if diff.regressed:
        causes.append(f"{len(diff.regressed)} regressed branch(es)")
    if diff.new_unprobeable:
        causes.append(f"{len(diff.new_unprobeable)} new unprobeable query(ies)")
    if diff.new_probe_errors:
        causes.append(f"{len(diff.new_probe_errors)} new probe error(s)")
    if diff.delta_pct < 0.0:
        causes.append(f"coverage dropped by {diff.delta_pct:.2f} pp")
    return "FAIL: SQL coverage regression detected: " + ", ".join(causes) + "."


def _evaluate_floor_gate(state: _PluginState, report: SqlCoverageReport) -> str | None:
    if state.fail_under is None:
        return None
    if state.fail_under > 0.0 and report.total_branches == 0:
        return (
            f"FAIL: Required SQL branch coverage >= {state.fail_under:.1f}%, "
            "but 0 coverable SQL branches were observed."
        )
    if report.total_branches > 0 and report.coverage_pct < state.fail_under:
        return (
            f"FAIL: SQL branch coverage {report.coverage_pct:.2f}% "
            f"({report.covered_branches}/{report.total_branches}) "
            f"is below --pgdorm-sql-cov-fail-under={state.fail_under:.1f}%."
        )
    return None


def _evaluate_gates(state: _PluginState, report: SqlCoverageReport) -> list[str]:
    failures: list[str] = []
    if state.incomplete_workers:
        failures.append(
            f"Incomplete xdist SQL coverage workers ({len(state.incomplete_workers)}): "
            + "; ".join(state.incomplete_workers)
        )
    if state.fail_on_probe_error and report.probe_error_queries:
        failures.append(
            f"FAIL: {len(report.probe_error_queries)} query(ies) recorded SQL coverage "
            "probe errors (--pgdorm-sql-cov-fail-on-probe-error)."
        )
    if state.fail_on_unprobeable and report.unacknowledged_unprobeable_queries:
        n_unack = len(report.unacknowledged_unprobeable_queries)
        failures.append(
            f"FAIL: {n_unack} unacknowledged unprobeable query(ies) "
            "(--pgdorm-sql-cov-fail-on-unprobeable)."
        )
    if state.fail_on_stale_ack and report.stale_unprobeable_acks:
        n_stale = len(report.stale_unprobeable_acks)
        failures.append(
            f"FAIL: {n_stale} stale .allow_unprobeable(...) acknowledgment(s) "
            "(--pgdorm-sql-cov-fail-on-stale-ack)."
        )
    floor_msg = _evaluate_floor_gate(state, report)
    if floor_msg is not None:
        failures.append(floor_msg)
    if state.final_diff is not None:
        reg_msg = _evaluate_regression(
            state.final_diff, fail_on_regression=state.fail_on_regression
        )
        if reg_msg is not None:
            failures.append(reg_msg)
    return failures


def pytest_sessionfinish(session: pytest.Session) -> None:
    cfg = session.config
    state: _PluginState | None = cfg.stash.get(_STATE_KEY, None)
    if state is None:
        return
    local_report = state.recorder.report()
    if state.is_worker:
        workeroutput = getattr(cfg, "workeroutput", None)
        if isinstance(workeroutput, dict):
            workeroutput.update({_XDIST_KEY: local_report.to_payload()})
        return

    merged = local_report.merge(*state.worker_reports) if state.worker_reports else local_report
    state.final_report = merged
    if state.baseline is not None:
        state.final_diff = merged.diff(state.baseline)
    state.targets.write_files(merged, base_dir=state.base_dir)
    state.failure_lines = _evaluate_gates(state, merged)
    if state.failure_lines and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    state: _PluginState | None = config.stash.get(_STATE_KEY, None)
    if state is None or state.is_worker or state.final_report is None:
        return
    if state.targets.show_term:
        terminalreporter.section("pgdorm SQL branch coverage", sep="-")
        rendered = state.final_report.format_term(
            show_missing=state.targets.show_missing,
            base_dir=state.base_dir,
        )
        for line in rendered.splitlines():
            terminalreporter.write_line(line)
    if state.final_diff is not None:
        terminalreporter.section("pgdorm SQL coverage diff", sep="-")
        for line in state.final_diff.format_term(base_dir=state.base_dir).splitlines():
            terminalreporter.write_line(line)
    if state.incomplete_workers:
        terminalreporter.write_line(
            f"WARNING: incomplete xdist SQL coverage worker(s): "
            f"{', '.join(state.incomplete_workers)}",
            red=True,
        )
    for msg in state.failure_lines:
        terminalreporter.write_line(msg, red=True)


def pytest_unconfigure(config: pytest.Config) -> None:
    state: _PluginState | None = config.stash.get(_STATE_KEY, None)
    if state is None:
        return
    state.recorder.uninstall_session()
    del config.stash[_STATE_KEY]


def _normalize_marker_sources(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, Sequence) and all(isinstance(x, str) for x in raw):
        return tuple(raw)
    raise pytest.UsageError("@pytest.mark.sql_cov(sources=...) expects a str or sequence of str.")


def _normalize_marker_root(raw: object) -> Path | str | None:
    if raw is None or isinstance(raw, (str, Path)):
        return raw
    raise pytest.UsageError("@pytest.mark.sql_cov(root=...) expects a Path, str, or None.")


def make_default_sql_cov_recorder() -> SqlCoverageRecorder:
    return SqlCoverageRecorder()


def _apply_marker_overrides(
    base: SqlCoverageConfig, kwargs: Mapping[str, object]
) -> SqlCoverageConfig:
    unknown = set(kwargs) - _VALID_MARKER_KEYS
    if unknown:
        raise pytest.UsageError(f"Unknown @pytest.mark.sql_cov kwargs: {sorted(unknown)}")
    return replace(
        base,
        sources=_normalize_marker_sources(kwargs.get("sources"))
        if "sources" in kwargs
        else base.sources,
        omit=_normalize_marker_sources(kwargs.get("omit")) if "omit" in kwargs else base.omit,
        root=_normalize_marker_root(kwargs.get("root")) if "root" in kwargs else base.root,
        capture_probe_sql=(
            bool(kwargs.get("capture_probe_sql"))
            if "capture_probe_sql" in kwargs
            else base.capture_probe_sql
        ),
        strict=bool(kwargs.get("strict")) if "strict" in kwargs else base.strict,
        exact_counts=(
            bool(kwargs.get("exact_counts")) if "exact_counts" in kwargs else base.exact_counts
        ),
        include_internal=(
            bool(kwargs.get("include_internal"))
            if "include_internal" in kwargs
            else base.include_internal
        ),
        include_unexecuted_prepared=(
            bool(kwargs.get("include_unexecuted_prepared"))
            if "include_unexecuted_prepared" in kwargs
            else base.include_unexecuted_prepared
        ),
    )


def make_sql_cov_recorder(request: pytest.FixtureRequest) -> SqlCoverageRecorder:
    state: _PluginState | None = request.config.stash.get(_STATE_KEY, None)
    cfg = SqlCoverageConfig(
        sources=(),
        omit=state.omit if state is not None else (),
        capture_probe_sql=state.targets.needs_probe_sql if state is not None else False,
        root=state.base_dir if state is not None else None,
        strict=state.strict if state is not None else False,
        exact_counts=state.exact_counts if state is not None else False,
        include_internal=False,
        include_unexecuted_prepared=False,
    )
    marker = request.node.get_closest_marker("sql_cov")
    if marker is not None:
        cfg = _apply_marker_overrides(cfg, marker.kwargs)
    return SqlCoverageRecorder(cfg)


@pytest.fixture
def sql_cov(request: pytest.FixtureRequest | None = None) -> Iterator[SqlCoverageRecorder]:
    rec = make_sql_cov_recorder(request) if request is not None else make_default_sql_cov_recorder()
    with rec:
        yield rec


__all__ = [
    "_evaluate_regression",
    "make_default_sql_cov_recorder",
    "make_sql_cov_recorder",
    "pytest_addoption",
    "pytest_configure",
    "pytest_sessionfinish",
    "pytest_terminal_summary",
    "pytest_testnodedown",
    "pytest_unconfigure",
    "sql_cov",
]
