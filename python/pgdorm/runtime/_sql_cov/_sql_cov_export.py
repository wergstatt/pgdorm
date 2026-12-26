"""Lazy-loaded CI report exporters (LCOV, Cobertura XML, GitLab Code Quality, SQL probes)."""

import json
from pathlib import Path

from pgdorm.runtime._sql_cov._export_formats import (
    ReportProto,
    _build_ack_codequality_findings,
    _build_codequality_findings,
    _format_lcov_file,
    _format_probe_sql_entry,
    _group_queries_by_file,
    _query_sort_key,
    _rel_posix_path,
)

__all__ = [
    "_query_sort_key",
    "_rel_posix_path",
    "render_cobertura",
    "render_codequality",
    "render_lcov",
    "render_probes_sql",
]


def render_lcov(report: ReportProto, *, base_dir: Path) -> str:
    """Render a standard LCOV tracefile (`SF`/`DA`/`BRDA`/`BRF`/`BRH`/`LF`/`LH`)."""
    by_file = _group_queries_by_file(report.queries, base_dir)
    if not by_file:
        return ""
    lines: list[str] = []
    for rel_path, entries in by_file.items():
        lines.extend(_format_lcov_file(rel_path, entries))
    return "\n".join(lines) + "\n"


def render_cobertura(report: ReportProto, *, base_dir: Path, timestamp: int = 0) -> str:
    """Render a strict `coverage-04.dtd` Cobertura XML report."""
    from pgdorm.runtime._sql_cov._cobertura import (  # noqa: PLC0415 — lazy stdlib xml import
        render_cobertura_xml,
    )

    return render_cobertura_xml(report, base_dir=base_dir, timestamp=timestamp)


def render_codequality(report: ReportProto, *, base_dir: Path, indent: int = 2) -> str:
    """Render a GitLab Free Code Quality JSON array for inline MR diff annotations."""
    by_file = _group_queries_by_file(report.queries, base_dir)
    findings: list[dict[str, object]] = []
    for rel_path, entries in by_file.items():
        findings.extend(_build_codequality_findings(rel_path, entries))
    findings.extend(
        _build_ack_codequality_findings(
            report.queries,
            base_dir,
            expect_unprobeable=True,
            tag="unprobeable",
            check_name="pgdorm.sql_coverage.unprobeable",
            severity="major",
        )
    )
    findings.extend(
        _build_ack_codequality_findings(
            report.queries,
            base_dir,
            expect_unprobeable=False,
            tag="stale_ack",
            check_name="pgdorm.sql_coverage.stale_unprobeable_ack",
            severity="minor",
        )
    )
    return json.dumps(findings, indent=indent)


def render_probes_sql(report: ReportProto, *, base_dir: Path) -> str:
    """Render a deterministic, auditable SQL file listing every query and its coverage probe."""
    ordered = sorted(report.queries, key=_query_sort_key)
    lines: list[str] = [
        f"-- pgdorm SQL Branch Coverage Probes "
        f"({report.covered_branches}/{report.total_branches} branches, {report.coverage_pct:.1f}%)",
    ]
    for idx, q in enumerate(ordered, start=1):
        lines.append("")
        lines.extend(_format_probe_sql_entry(idx, q, base_dir))
    return "\n".join(lines) + "\n"
