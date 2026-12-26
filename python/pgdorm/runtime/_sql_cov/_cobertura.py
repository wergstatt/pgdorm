"""Cobertura XML (`coverage-04.dtd`) serializer for SQL branch coverage reports."""

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

from pgdorm.runtime._sql_cov._export_formats import (
    _SCHEMA_VERSION,
    ReportProto,
    _CallsiteProto,
    _cobertura_rate,
    _group_decisions,
    _group_queries_by_file,
    _package_name,
    _QueryProto,
)


def _append_cobertura_conditions(
    conds_el: ET.Element,
    line_queries: Sequence[_QueryProto],
) -> None:
    block_id = 0
    for q in line_queries:
        for decision in _group_decisions(q):
            d_tot = len(decision)
            d_cov = sum(1 for _, _, is_hit in decision if is_hit)
            d_pct = (100 * d_cov) // d_tot
            ET.SubElement(
                conds_el,
                "condition",
                {
                    "number": str(block_id),
                    "type": "jump" if d_tot <= 2 else "switch",
                    "coverage": f"{d_pct}%",
                },
            )
            block_id += 1


def _build_cobertura_lines(
    entries: Sequence[tuple[_CallsiteProto, _QueryProto]],
) -> tuple[ET.Element, int, int, int, int]:
    by_line: dict[int, list[_QueryProto]] = {}
    for cs, q in entries:
        by_line.setdefault(cs.line, []).append(q)
    lines_el = ET.Element("lines")
    lines_cov = lines_valid = br_cov = br_valid = 0
    for line_no, line_queries in by_line.items():
        line_hits = sum(q.executions for q in line_queries)
        line_br_cov = sum(q.covered_count for q in line_queries)
        line_br_valid = sum(q.total_count for q in line_queries)
        lines_valid += 1
        if line_hits > 0:
            lines_cov += 1
        br_cov += line_br_cov
        br_valid += line_br_valid
        pct = (100 * line_br_cov) // line_br_valid
        line_el = ET.SubElement(
            lines_el,
            "line",
            {
                "number": str(line_no),
                "hits": str(line_hits),
                "branch": "true",
                "condition-coverage": f"{pct}% ({line_br_cov}/{line_br_valid})",
            },
        )
        conds_el = ET.SubElement(line_el, "conditions")
        _append_cobertura_conditions(conds_el, line_queries)
    return lines_el, lines_cov, lines_valid, br_cov, br_valid


def _build_cobertura_class(
    rel_path: str,
    entries: Sequence[tuple[_CallsiteProto, _QueryProto]],
) -> tuple[ET.Element, int, int, int, int]:
    class_lines, lc, lv, bc, bv = _build_cobertura_lines(entries)
    cls_el = ET.Element(
        "class",
        {
            "name": Path(rel_path).name,
            "filename": rel_path,
            "line-rate": _cobertura_rate(lc, lv),
            "branch-rate": _cobertura_rate(bc, bv),
            "complexity": "0",
        },
    )
    methods_el = ET.SubElement(cls_el, "methods")
    by_func: dict[str, list[tuple[_CallsiteProto, _QueryProto]]] = {}
    for item in entries:
        by_func.setdefault(item[0].function, []).append(item)
    for func_name, func_entries in sorted(by_func.items()):
        m_lines, mlc, mlv, mbc, mbv = _build_cobertura_lines(func_entries)
        method_el = ET.SubElement(
            methods_el,
            "method",
            {
                "name": func_name,
                "signature": "()",
                "line-rate": _cobertura_rate(mlc, mlv),
                "branch-rate": _cobertura_rate(mbc, mbv),
                "complexity": "0",
            },
        )
        method_el.append(m_lines)
    cls_el.append(class_lines)
    return cls_el, lc, lv, bc, bv


def render_cobertura_xml(report: ReportProto, *, base_dir: Path, timestamp: int = 0) -> str:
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
