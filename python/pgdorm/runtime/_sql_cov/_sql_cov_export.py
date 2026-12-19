"""Lazy-loaded CI report exporters (LCOV, Cobertura XML, GitLab Code Quality, SQL probes)."""

import json
from pathlib import Path
from typing import Protocol
lazy import xml.etree.ElementTree as ET

from pgdorm.runtime._sql_cov._export_formats import (
    _SCHEMA_VERSION,
    _build_ack_codequality_findings,
    _build_cobertura_class,
    _build_codequality_findings,
    _CallsiteProto,
    _cobertura_rate,
    _format_lcov_file,
    _format_probe_sql_entry,
    _group_queries_by_file,
    _package_name,
    _query_sort_key,
    _QueryProto,
    _rel_posix_path,
)


class _ReportProto(Protocol):
    @property
    def queries(self) -> tuple[_QueryProto, ...]: ...
    @property
    def total_branches(self) -> int: ...
    @property
    def covered_branches(self) -> int: ...
    @property
    def coverage_pct(self) -> float: ...


__all__ = [
    "_query_sort_key",
    "_rel_posix_path",
    "render_cobertura",
    "render_codequality",
    "render_lcov",
    "render_probes_sql",
]


def render_lcov(report: _ReportProto, *, base_dir: Path) -> str:
    """Render a standard LCOV tracefile (`SF`/`DA`/`BRDA`/`BRF`/`BRH`/`LF`/`LH`)."""
    by_file = _group_queries_by_file(report.queries, base_dir)
    if not by_file:
        return ""
    lines: list[str] = []
    for rel_path, entries in by_file.items():
        lines.extend(_format_lcov_file(rel_path, entries))
    return "\n".join(lines) + "\n"


def render_cobertura(report: _ReportProto, *, base_dir: Path, timestamp: int = 0) -> str:
    """Render a strict `coverage-04.dtd` Cobertura XML report."""
    by_file = _group_queries_by_file(report.queries, base_dir)
    by_pkg: dict[str, list[tuple[str, list[tuple[_CallsiteProto, _QueryProto]]]]] = {}
    for rel_path, entries in by_file.items():
        by_pkg.setdefault(_package_name(rel_path), []).append((rel_path, entries))

    packages_el = ET.Element("packages")
    tot_lc = tot_lv = tot_bc = tot_bv = 0
    for pkg_name, pkg_files in sorted(by_pkg.items()):
        pkg_lc = pkg_lv = pkg_bc = pkg_bv = 0
        classes_el = ET.Element("classes")
        for rel_path, entries in pkg_files:
            cls_el, lc, lv, bc, bv = _build_cobertura_class(rel_path, entries)
            classes_el.append(cls_el)
            pkg_lc += lc
            pkg_lv += lv
            pkg_bc += bc
            pkg_bv += bv
        pkg_el = ET.SubElement(
            packages_el,
            "package",
            {
                "name": pkg_name,
                "line-rate": _cobertura_rate(pkg_lc, pkg_lv),
                "branch-rate": _cobertura_rate(pkg_bc, pkg_bv),
                "complexity": "0",
            },
        )
        pkg_el.append(classes_el)
        tot_lc += pkg_lc
        tot_lv += pkg_lv
        tot_bc += pkg_bc
        tot_bv += pkg_bv

    root_el = ET.Element(
        "coverage",
        {
            "line-rate": _cobertura_rate(tot_lc, tot_lv),
            "branch-rate": _cobertura_rate(tot_bc, tot_bv),
            "lines-covered": str(tot_lc),
            "lines-valid": str(tot_lv),
            "branches-covered": str(tot_bc),
            "branches-valid": str(tot_bv),
            "complexity": "0",
            "version": str(_SCHEMA_VERSION),
            "timestamp": str(timestamp),
        },
    )
    sources_el = ET.SubElement(root_el, "sources")
    ET.SubElement(sources_el, "source").text = "."
    root_el.append(packages_el)
    ET.indent(root_el, space="  ")
    xml_body = ET.tostring(root_el, encoding="unicode")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE coverage SYSTEM "http://cobertura.sourceforge.net/xml/coverage-04.dtd">\n'
        f"{xml_body}\n"
    )


def render_codequality(report: _ReportProto, *, base_dir: Path, indent: int = 2) -> str:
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


def render_probes_sql(report: _ReportProto, *, base_dir: Path) -> str:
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
