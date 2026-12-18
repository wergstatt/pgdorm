"""Lazy-loaded CI report exporters (LCOV, Cobertura XML, GitLab Code Quality, SQL probes)."""

import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pgdorm.enums import SqlBranchKind

_SCHEMA_VERSION = 1


class _CallsiteProto(Protocol):
    @property
    def file(self) -> str: ...
    @property
    def line(self) -> int: ...
    @property
    def function(self) -> str: ...


class _BranchProto(Protocol):
    @property
    def branch_id(self) -> str: ...
    @property
    def kind(self) -> SqlBranchKind: ...
    @property
    def outcome(self) -> str: ...
    @property
    def sql_fragment(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def decision_id(self) -> int: ...


class _QueryProto(Protocol):
    @property
    def shape_hash(self) -> str: ...
    @property
    def sql(self) -> str: ...
    @property
    def op_tag(self) -> str | None: ...
    @property
    def callsites(self) -> tuple[_CallsiteProto, ...]: ...
    @property
    def branches(self) -> tuple[_BranchProto, ...]: ...
    @property
    def hit_mask(self) -> int: ...
    @property
    def hit_counts(self) -> tuple[int, ...]: ...
    @property
    def executions(self) -> int: ...
    @property
    def unprobeable_reason(self) -> str | None: ...
    @property
    def unprobeable_ack_reason(self) -> str | None: ...
    @property
    def probe_sql(self) -> str | None: ...
    @property
    def probe_timing(self) -> str | None: ...
    @property
    def total_count(self) -> int: ...
    @property
    def covered_count(self) -> int: ...


class _ReportProto(Protocol):
    @property
    def queries(self) -> tuple[_QueryProto, ...]: ...
    @property
    def total_branches(self) -> int: ...
    @property
    def covered_branches(self) -> int: ...
    @property
    def coverage_pct(self) -> float: ...


def _rel_posix_path(file_path: str, base_dir: Path) -> str:
    raw = file_path.replace("\\", "/")
    p = Path(raw)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(base_dir).as_posix()
    except ValueError:
        return p.as_posix()


def _query_sort_key(q: _QueryProto) -> tuple[str, int, str]:
    if q.callsites:
        first = q.callsites[0]
        return (first.file, first.line, q.shape_hash)
    return ("", 0, q.shape_hash)


def _group_decisions(q: _QueryProto) -> list[list[tuple[_BranchProto, int, bool]]]:
    groups: dict[int, list[tuple[_BranchProto, int, bool]]] = {}
    for idx, branch in enumerate(q.branches):
        is_hit = bool((q.hit_mask >> idx) & 1)
        count = q.hit_counts[idx] if idx < len(q.hit_counts) else (1 if is_hit else 0)
        groups.setdefault(branch.decision_id, []).append((branch, count, is_hit))
    return list(groups.values())


def _decision_diagnosis(decision: Sequence[tuple[_BranchProto, int, bool]]) -> str:
    hit_outcomes = [b.outcome for b, _, is_hit in decision if is_hit]
    if not hit_outcomes:
        return "never evaluated"
    if len(hit_outcomes) == 1:
        return f"always {hit_outcomes[0]}"
    return ""


def _group_queries_by_file(
    queries: tuple[_QueryProto, ...],
    base_dir: Path,
) -> dict[str, list[tuple[_CallsiteProto, _QueryProto]]]:
    by_file: dict[str, list[tuple[_CallsiteProto, _QueryProto]]] = {}
    for q in queries:
        if q.unprobeable_reason is not None or q.total_count == 0 or not q.callsites:
            continue
        primary = q.callsites[0]
        rel = _rel_posix_path(primary.file, base_dir)
        by_file.setdefault(rel, []).append((primary, q))
    for entries in by_file.values():
        entries.sort(key=lambda item: (item[0].line, item[1].shape_hash))
    return dict(sorted(by_file.items()))


def _format_lcov_decision(
    line_no: int,
    block_id: int,
    executions: int,
    decision: Sequence[tuple[_BranchProto, int, bool]],
) -> tuple[list[str], int, int]:
    lines: list[str] = []
    brh = 0
    for branch_idx, (_branch, count, is_hit) in enumerate(decision):
        taken_count = max(count, 1) if is_hit else 0
        taken = "-" if executions == 0 else str(taken_count)
        lines.append(f"BRDA:{line_no},{block_id},{branch_idx},{taken}")
        if is_hit:
            brh += 1
    return lines, len(decision), brh


def _format_lcov_line_branches(
    line_no: int,
    line_queries: Sequence[_QueryProto],
) -> tuple[list[str], int, int]:
    brda_lines: list[str] = []
    brf = 0
    brh = 0
    block_id = 0
    for q in line_queries:
        for decision in _group_decisions(q):
            d_lines, d_brf, d_brh = _format_lcov_decision(line_no, block_id, q.executions, decision)
            brda_lines.extend(d_lines)
            brf += d_brf
            brh += d_brh
            block_id += 1
    return brda_lines, brf, brh


def _format_lcov_file(
    rel_path: str,
    entries: Sequence[tuple[_CallsiteProto, _QueryProto]],
) -> list[str]:
    by_line: dict[int, list[_QueryProto]] = {}
    for cs, q in entries:
        by_line.setdefault(cs.line, []).append(q)
    da_lines: list[str] = []
    brda_lines: list[str] = []
    lf = lh = brf = brh = 0
    for line_no, line_queries in by_line.items():
        line_execs = sum(q.executions for q in line_queries)
        da_lines.append(f"DA:{line_no},{line_execs}")
        lf += 1
        if line_execs > 0:
            lh += 1
        line_brda, l_brf, l_brh = _format_lcov_line_branches(line_no, line_queries)
        brda_lines.extend(line_brda)
        brf += l_brf
        brh += l_brh
    return [
        "TN:pgdorm-sql",
        f"SF:{rel_path}",
        *da_lines,
        *brda_lines,
        f"BRF:{brf}",
        f"BRH:{brh}",
        f"LF:{lf}",
        f"LH:{lh}",
        "end_of_record",
    ]


def _cobertura_rate(covered: int, total: int) -> str:
    if total == 0 or covered >= total:
        return "1"
    if covered <= 0:
        return "0"
    clamped = min(max(covered / total, 0.0001), 0.9999)
    return f"{clamped:.4g}"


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


def _package_name(rel_path: str) -> str:
    parent = Path(rel_path).parent.as_posix()
    return "." if parent in ("", ".") else parent.replace("/", ".")


def _build_codequality_findings(
    rel_path: str,
    entries: Sequence[tuple[_CallsiteProto, _QueryProto]],
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for cs, q in entries:
        for decision in _group_decisions(q):
            diag = _decision_diagnosis(decision)
            diag_suffix = f" — {diag}" if diag else ""
            for branch, _count, is_hit in decision:
                if is_hit:
                    continue
                fp = hashlib.sha256(
                    f"{q.shape_hash}:{branch.branch_id}:{rel_path}:{cs.line}".encode()
                ).hexdigest()[:32]
                findings.append(
                    {
                        "description": (
                            f"Uncovered SQL branch ({branch.kind.value}:{branch.outcome}"
                            f"{diag_suffix}): {branch.sql_fragment}"
                        ),
                        "check_name": f"pgdorm.sql_coverage.{branch.kind.value}",
                        "fingerprint": fp,
                        "severity": "minor",
                        "location": {
                            "path": rel_path,
                            "lines": {"begin": cs.line},
                        },
                    }
                )
    return findings


def _build_unprobeable_codequality_findings(
    queries: tuple[_QueryProto, ...],
    base_dir: Path,
) -> list[dict[str, object]]:
    items: list[tuple[str, int, str, _QueryProto]] = []
    for q in queries:
        if q.unprobeable_reason is None or q.unprobeable_ack_reason is not None or not q.callsites:
            continue
        cs = q.callsites[0]
        rel_path = _rel_posix_path(cs.file, base_dir)
        items.append((rel_path, cs.line, q.shape_hash, q))
    items.sort(key=lambda item: (item[0], item[1], item[2]))
    findings: list[dict[str, object]] = []
    for rel_path, line_no, shape_hash, q in items:
        fp = hashlib.sha256(f"{shape_hash}:unprobeable:{rel_path}:{line_no}".encode()).hexdigest()[
            :32
        ]
        findings.append(
            {
                "description": (
                    f"Unacknowledged unprobeable SQL query ({q.unprobeable_reason}): "
                    "refactor to the coverage-verifiable arm or call "
                    ".allow_unprobeable(reason=...)"
                ),
                "check_name": "pgdorm.sql_coverage.unprobeable",
                "fingerprint": fp,
                "severity": "major",
                "location": {
                    "path": rel_path,
                    "lines": {"begin": line_no},
                },
            }
        )
    return findings


def _build_stale_ack_codequality_findings(
    queries: tuple[_QueryProto, ...],
    base_dir: Path,
) -> list[dict[str, object]]:
    items: list[tuple[str, int, str, _QueryProto]] = []
    for q in queries:
        if q.unprobeable_reason is not None or q.unprobeable_ack_reason is None or not q.callsites:
            continue
        cs = q.callsites[0]
        rel_path = _rel_posix_path(cs.file, base_dir)
        items.append((rel_path, cs.line, q.shape_hash, q))
    items.sort(key=lambda item: (item[0], item[1], item[2]))
    findings: list[dict[str, object]] = []
    for rel_path, line_no, shape_hash, q in items:
        fp = hashlib.sha256(f"{shape_hash}:stale_ack:{rel_path}:{line_no}".encode()).hexdigest()[
            :32
        ]
        findings.append(
            {
                "description": (
                    f"Stale .allow_unprobeable(reason={q.unprobeable_ack_reason!r}) "
                    "acknowledgment: query is now probeable; remove the stale annotation"
                ),
                "check_name": "pgdorm.sql_coverage.stale_unprobeable_ack",
                "fingerprint": fp,
                "severity": "minor",
                "location": {
                    "path": rel_path,
                    "lines": {"begin": line_no},
                },
            }
        )
    return findings


def _format_probe_branch_line(q: _QueryProto, b_idx: int, branch: _BranchProto) -> str:
    is_hit = bool((q.hit_mask >> b_idx) & 1)
    count = q.hit_counts[b_idx] if b_idx < len(q.hit_counts) else (1 if is_hit else 0)
    tag = f"HIT x{max(count, 1)}" if is_hit else "MISS"
    return (
        f"--   [{tag}] {branch.kind.value}:{branch.outcome} — "
        f"{branch.sql_fragment} ({branch.description})"
    )


def _format_probe_sql_entry(idx: int, q: _QueryProto, base_dir: Path) -> list[str]:
    op_part = q.op_tag or "none"
    timing_part = q.probe_timing or "none"
    lines: list[str] = [
        f"-- #{idx}  shape={q.shape_hash}  op_tag={op_part}  "
        f"execs={q.executions}  branches={q.covered_count}/{q.total_count}  timing={timing_part}",
    ]
    if q.callsites:
        cs = q.callsites[0]
        lines.append(f"-- callsite: {_rel_posix_path(cs.file, base_dir)}:{cs.line} ({cs.function})")
    lines.extend(_format_probe_branch_line(q, i, b) for i, b in enumerate(q.branches))
    lines.append("-- Original SQL:")
    lines.extend(f"--   {raw_line}" if raw_line else "--" for raw_line in q.sql.splitlines())
    if q.unprobeable_reason is not None:
        lines.append(f"-- (unprobeable: {q.unprobeable_reason})")
    elif q.probe_sql is None:
        lines.append("-- (no SQL probe: result-derived or branchless)")
    else:
        lines.append(f"{q.probe_sql.strip().rstrip(';')};")
    return lines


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
    findings.extend(_build_unprobeable_codequality_findings(report.queries, base_dir))
    findings.extend(_build_stale_ack_codequality_findings(report.queries, base_dir))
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
