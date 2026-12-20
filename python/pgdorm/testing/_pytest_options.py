"""CLI option parsing and threshold/regression evaluation for the SQL coverage pytest plugin."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from pgdorm.typing import SqlCoverageDiff, SqlCoverageReport, SqlReportTargets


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
