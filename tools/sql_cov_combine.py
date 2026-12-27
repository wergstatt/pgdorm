"""Combine JSON SQL AST branch coverage reports, export CI formats, and enforce the floor."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from archmap.metrics import load_budget
from pgdorm.testing import SqlCoverageReport

_APP = typer.Typer(
    name="sql_cov_combine.py",
    help=__doc__,
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ExportPaths:
    """Optional output paths for combined SQL branch coverage artifacts."""

    json_out: Path | None = None
    lcov_out: Path | None = None
    cobertura_out: Path | None = None
    codequality_out: Path | None = None
    probes_out: Path | None = None


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_exports(
    report: SqlCoverageReport,
    *,
    exports: ExportPaths,
    base_dir: Path | None,
) -> None:
    if exports.json_out is not None:
        _write_text(exports.json_out, report.to_json())
    if exports.lcov_out is not None:
        _write_text(exports.lcov_out, report.to_lcov(base_dir=base_dir))
    if exports.cobertura_out is not None:
        _write_text(exports.cobertura_out, report.to_cobertura(base_dir=base_dir))
    if exports.codequality_out is not None:
        _write_text(exports.codequality_out, report.to_codequality(base_dir=base_dir))
    if exports.probes_out is not None:
        _write_text(exports.probes_out, report.to_probes_sql(base_dir=base_dir))


def combine_sql_coverage(
    inputs: Sequence[Path],
    *,
    exports: ExportPaths = ExportPaths(),
    base_dir: Path | None = None,
    fail_under: float | None = None,
    fail_on_probe_error: bool = True,
    fail_on_unprobeable: bool = False,
    fail_on_stale_ack: bool = False,
) -> tuple[SqlCoverageReport, float, str | None]:
    """Merge JSON reports from `inputs`, write requested exports, and check CI gates."""
    if not inputs:
        raise ValueError("At least one SQL coverage JSON report path is required.")
    threshold = load_budget().sql_branch_cov if fail_under is None else fail_under
    if not (0.0 <= threshold <= 100.0):
        raise ValueError(f"fail_under must be between 0.0 and 100.0, got {threshold}")
    report = SqlCoverageReport.merge_json_files(inputs)
    _write_exports(report, exports=exports, base_dir=base_dir)

    if fail_on_probe_error and report.probe_error_queries:
        return (
            report,
            threshold,
            f"SQL coverage observed {len(report.probe_error_queries)} query(ies) with "
            "probe errors (--fail-on-probe-error).",
        )
    if fail_on_unprobeable and report.unacknowledged_unprobeable_queries:
        unack = report.unacknowledged_unprobeable_queries
        return (
            report,
            threshold,
            f"SQL coverage observed {len(unack)} unacknowledged unprobeable query(ies) "
            "(--fail-on-unprobeable); refactor to the coverage-verifiable arm "
            "or call .allow_unprobeable(reason=...).",
        )
    if fail_on_stale_ack and report.stale_unprobeable_acks:
        stale = report.stale_unprobeable_acks
        return (
            report,
            threshold,
            f"SQL coverage observed {len(stale)} stale .allow_unprobeable(...) "
            "acknowledgment(s) on now-probeable query(ies) (--fail-on-stale-ack).",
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


@_APP.command()
def _run_cli(
    inputs: Annotated[list[Path], typer.Argument(help="SQL coverage JSON report files to merge.")],
    *,
    json_out: Annotated[
        Path | None,
        typer.Option(
            "--json-out", help="Optional path to write the merged SQL coverage JSON report."
        ),
    ] = None,
    lcov_out: Annotated[
        Path | None,
        typer.Option("--lcov-out", help="Optional path to write the merged LCOV tracefile."),
    ] = None,
    cobertura_out: Annotated[
        Path | None,
        typer.Option(
            "--cobertura-out", help="Optional path to write the merged Cobertura XML report."
        ),
    ] = None,
    codequality_out: Annotated[
        Path | None,
        typer.Option(
            "--codequality-out", help="Optional path to write the GitLab Code Quality JSON report."
        ),
    ] = None,
    probes_out: Annotated[
        Path | None,
        typer.Option(
            "--probes-out", help="Optional path to write the auditable SQL coverage probes file."
        ),
    ] = None,
    base_dir: Annotated[
        Path | None,
        typer.Option(
            "--base-dir",
            help="Base directory for repo-relative POSIX paths in exported reports.",
        ),
    ] = None,
    fail_under: Annotated[
        float | None,
        typer.Option(
            "--fail-under",
            help="Minimum SQL branch coverage % (defaults to budget.toml sql_branch_cov).",
        ),
    ] = None,
    fail_on_probe_error: Annotated[
        bool,
        typer.Option(
            "--fail-on-probe-error/--no-fail-on-probe-error",
            help="Fail if any query recorded SQL coverage probe errors.",
        ),
    ] = True,
    fail_on_unprobeable: Annotated[
        bool,
        typer.Option(
            "--fail-on-unprobeable/--no-fail-on-unprobeable",
            help="Fail if any unprobeable query lacks .allow_unprobeable(reason=...).",
        ),
    ] = False,
    fail_on_stale_ack: Annotated[
        bool,
        typer.Option(
            "--fail-on-stale-ack/--no-fail-on-stale-ack",
            help="Fail if any now-probeable query carries a stale .allow_unprobeable(...).",
        ),
    ] = False,
    show_missing: Annotated[
        bool,
        typer.Option(
            "--show-missing/--no-show-missing",
            help="Print missed SQL branches in the terminal summary.",
        ),
    ] = True,
) -> None:
    exports = ExportPaths(
        json_out=json_out,
        lcov_out=lcov_out,
        cobertura_out=cobertura_out,
        codequality_out=codequality_out,
        probes_out=probes_out,
    )
    report, threshold, failure = combine_sql_coverage(
        inputs,
        exports=exports,
        base_dir=base_dir,
        fail_under=fail_under,
        fail_on_probe_error=fail_on_probe_error,
        fail_on_unprobeable=fail_on_unprobeable,
        fail_on_stale_ack=fail_on_stale_ack,
    )
    print(report.format_term(show_missing=show_missing, base_dir=base_dir))
    if failure is not None:
        print(f"FAIL: {failure}", file=sys.stderr)
        raise typer.Exit(1)
    print(
        f"OK: Combined SQL branch coverage {report.covered_branches}/{report.total_branches} "
        f"({report.coverage_pct:.2f}% >= floor {threshold:.1f}%)."
    )


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
