"""Combine JSON SQL AST branch coverage reports, export CI formats, and enforce the floor."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from archmap.metrics import load_budget
from pgdorm.testing import SqlCoverageReport

_APP = App(name="sql_cov_combine.py", help=__doc__)


@dataclass(frozen=True, kw_only=True, slots=True)
class ExportPaths:
    """Optional output paths for combined SQL branch coverage artifacts."""

    json_out: Annotated[
        Path | None,
        Parameter(help="Optional path to write the merged SQL coverage JSON report."),
    ] = None
    lcov_out: Annotated[
        Path | None,
        Parameter(help="Optional path to write the merged LCOV tracefile."),
    ] = None
    cobertura_out: Annotated[
        Path | None,
        Parameter(help="Optional path to write the merged Cobertura XML report."),
    ] = None
    codequality_out: Annotated[
        Path | None,
        Parameter(help="Optional path to write the GitLab Code Quality JSON report."),
    ] = None


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_exports(
    report: SqlCoverageReport,
    *,
    json_out: Path | None,
    lcov_out: Path | None,
    cobertura_out: Path | None,
    codequality_out: Path | None,
    base_dir: Path | None,
) -> None:
    if json_out is not None:
        _write_text(json_out, report.to_json())
    if lcov_out is not None:
        _write_text(lcov_out, report.to_lcov(base_dir=base_dir))
    if cobertura_out is not None:
        _write_text(cobertura_out, report.to_cobertura(base_dir=base_dir))
    if codequality_out is not None:
        _write_text(codequality_out, report.to_codequality(base_dir=base_dir))


def combine_sql_coverage(
    inputs: Sequence[Path],
    *,
    json_out: Path | None = None,
    lcov_out: Path | None = None,
    cobertura_out: Path | None = None,
    codequality_out: Path | None = None,
    base_dir: Path | None = None,
    fail_under: float | None = None,
    fail_on_probe_error: bool = True,
) -> tuple[SqlCoverageReport, float, str | None]:
    """Merge JSON reports from `inputs`, write requested exports, and check CI gates."""
    if not inputs:
        raise ValueError("At least one SQL coverage JSON report path is required.")
    threshold = load_budget().sql_branch_cov if fail_under is None else fail_under
    if not (0.0 <= threshold <= 100.0):
        raise ValueError(f"fail_under must be between 0.0 and 100.0, got {threshold}")
    report = SqlCoverageReport.merge_json_files(inputs)
    _write_exports(
        report,
        json_out=json_out,
        lcov_out=lcov_out,
        cobertura_out=cobertura_out,
        codequality_out=codequality_out,
        base_dir=base_dir,
    )

    if fail_on_probe_error and report.probe_error_queries:
        return (
            report,
            threshold,
            f"SQL coverage observed {len(report.probe_error_queries)} query(ies) with "
            "probe errors (--fail-on-probe-error).",
        )
    if threshold > 0.0 and report.total_branches == 0:
        return (
            report,
            threshold,
            f"Required SQL branch coverage >= {threshold:.1f}%, "
            "but 0 coverable SQL branches were observed.",
        )
    if report.total_branches > 0 and report.coverage_pct < threshold:
        return (
            report,
            threshold,
            f"Combined SQL branch coverage {report.coverage_pct:.2f}% "
            f"({report.covered_branches}/{report.total_branches}) "
            f"is below floor {threshold:.1f}%.",
        )
    return report, threshold, None


@_APP.default
def _run_cli(
    *inputs: Annotated[Path, Parameter(help="SQL coverage JSON report files to merge.")],
    exports: Annotated[ExportPaths, Parameter(name="*")] = ExportPaths(),
    base_dir: Annotated[
        Path | None,
        Parameter(help="Base directory for repo-relative POSIX paths in exported reports."),
    ] = None,
    fail_under: Annotated[
        float | None,
        Parameter(help="Minimum SQL branch coverage % (defaults to budget.toml sql_branch_cov)."),
    ] = None,
    fail_on_probe_error: Annotated[
        bool,
        Parameter(help="Fail if any query recorded SQL coverage probe errors."),
    ] = True,
    show_missing: Annotated[
        bool,
        Parameter(help="Print missed SQL branches in the terminal summary."),
    ] = True,
) -> int:
    report, threshold, failure = combine_sql_coverage(
        inputs,
        json_out=exports.json_out,
        lcov_out=exports.lcov_out,
        cobertura_out=exports.cobertura_out,
        codequality_out=exports.codequality_out,
        base_dir=base_dir,
        fail_under=fail_under,
        fail_on_probe_error=fail_on_probe_error,
    )
    print(report.format_term(show_missing=show_missing, base_dir=base_dir))
    if failure is not None:
        print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    print(
        f"OK: Combined SQL branch coverage {report.covered_branches}/{report.total_branches} "
        f"({report.coverage_pct:.2f}% >= floor {threshold:.1f}%)."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
