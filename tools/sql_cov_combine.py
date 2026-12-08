"""Combine JSON SQL AST branch coverage reports and enforce the budget floor."""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from archmap.metrics import load_budget
from pgdorm.testing import SqlCoverageReport

_APP = App(name="sql_cov_combine.py", help=__doc__)


def combine_sql_coverage(
    inputs: Sequence[Path],
    *,
    json_out: Path | None = None,
    fail_under: float | None = None,
) -> tuple[SqlCoverageReport, float, str | None]:
    """Merge JSON reports from `inputs`, optionally write `json_out`, and check `fail_under`."""
    if not inputs:
        raise ValueError("At least one SQL coverage JSON report path is required.")
    threshold = load_budget().sql_branch_cov if fail_under is None else fail_under
    if not (0.0 <= threshold <= 100.0):
        raise ValueError(f"fail_under must be between 0.0 and 100.0, got {threshold}")
    report = SqlCoverageReport.merge_json_files(inputs)
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(report.to_json(), encoding="utf-8")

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
    json_out: Annotated[
        Path | None,
        Parameter(help="Optional path to write the merged SQL coverage JSON report."),
    ] = None,
    fail_under: Annotated[
        float | None,
        Parameter(help="Minimum SQL branch coverage % (defaults to budget.toml sql_branch_cov)."),
    ] = None,
    show_missing: Annotated[
        bool,
        Parameter(help="Print missed SQL branches in the terminal summary."),
    ] = True,
) -> int:
    report, threshold, failure = combine_sql_coverage(
        inputs,
        json_out=json_out,
        fail_under=fail_under,
    )
    print(report.format_term(show_missing=show_missing))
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
