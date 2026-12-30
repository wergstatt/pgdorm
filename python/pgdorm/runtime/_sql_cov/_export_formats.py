"""CI and terminal exporters (term, LCOV, Cobertura XML, Code Quality, Probes SQL)."""

import hashlib
import json
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlQueryCoverage,
    _format_callsite,
    _format_query_label,
    _normalize_path_posix,
    _resolve_base_dir,
)

_XML_ATTR_TABLE = str.maketrans(
    {"&": "&amp;", "<": "&lt;", ">": "&gt;", "\n": "&#10;", "\r": "&#13;", "\t": "&#9;"}
)


def _quote_xml_attr(data: str) -> str:
    """Escape and quote an XML attribute value identically to `xml.sax.saxutils.quoteattr`."""
    esc = data.translate(_XML_ATTR_TABLE)
    if '"' in esc:
        return f'"{esc.replace('"', "&quot;")}"' if "'" in esc else f"'{esc}'"
    return f'"{esc}"'


def _branch_hit_count(q: SqlQueryCoverage, idx: int) -> int:
    if q.hit_counts:
        return q.hit_counts[idx]
    return 1 if (q.hit_mask >> idx) & 1 else 0


def _decision_diagnosis(q: SqlQueryCoverage, branch: SqlBranch) -> str | None:
    siblings = [(i, b) for i, b in enumerate(q.branches) if b.decision_id == branch.decision_id]
    hit_outcomes = [b.outcome for i, b in siblings if (q.hit_mask >> i) & 1]
    if not hit_outcomes:
        return "never evaluated"
    if len(hit_outcomes) == 1:
        return f"always {hit_outcomes[0]}"
    return None


def _format_unprobeable_tag(q: SqlQueryCoverage) -> str:
    prefix = "PARTIAL" if q.branches else "SKIP"
    if q.unprobeable_ack_reason:
        return f"{prefix} (ack: {q.unprobeable_ack_reason})"
    return f"{prefix} (UNACKNOWLEDGED)"


def _append_term_sections(
    lines: list[str],
    unprobeable: list[SqlQueryCoverage],
    stale_acks: list[SqlQueryCoverage],
    probe_errors: list[SqlQueryCoverage],
    resolved: Path,
) -> None:
    if unprobeable:
        lines.append(f"\nUnprobeable queries ({len(unprobeable)}):")
        for q in unprobeable:
            label = _format_query_label(q.shape_hash, q.op_tag, q.callsites, resolved)
            lines.append(f"  {_format_unprobeable_tag(q)} {label} — {q.unprobeable_reason}")
    if stale_acks:
        lines.append(f"\nStale allow_unprobeable acknowledgments ({len(stale_acks)}):")
        for q in stale_acks:
            label = _format_query_label(q.shape_hash, q.op_tag, q.callsites, resolved)
            lines.append(f"  STALE_ACK {label} — {q.unprobeable_ack_reason}")
    if probe_errors:
        lines.append(f"\nProbe errors ({len(probe_errors)}):")
        for q in probe_errors:
            label = _format_query_label(q.shape_hash, q.op_tag, q.callsites, resolved)
            for err in q.probe_errors:
                lines.append(f"  ERROR {label} — {err}")


def _append_query_term(
    lines: list[str], q: SqlQueryCoverage, *, show_missing: bool, resolved: Path
) -> None:
    label = _format_query_label(q.shape_hash, q.op_tag, q.callsites, resolved)
    lines.append(
        f"  {label}: {q.covered_count}/{q.total_count} "
        f"({q.coverage_pct:.1f}%) [{q.executions} execs]"
    )
    for note in q.probe_notes:
        lines.append(f"    NOTE {note}")
    if show_missing:
        for b in q.missed_branches:
            lines.append(
                f"    MISS {b.kind.value}:{b.outcome} — {b.sql_fragment} ({b.description})"
            )


def render_term(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    show_missing: bool = True,
    base_dir: Path | None = None,
    root: str | None = None,
) -> str:
    resolved = _resolve_base_dir(base_dir, root)
    lines = ["pgdorm SQL Branch Coverage"]
    branchless = 0
    unprobeable: list[SqlQueryCoverage] = []
    stale_acks: list[SqlQueryCoverage] = []
    probe_errors = [q for q in queries if q.probe_errors]

    for q in queries:
        if q.unprobeable_reason is not None:
            unprobeable.append(q)
            if q.branches:
                _append_query_term(lines, q, show_missing=show_missing, resolved=resolved)
            continue
        if q.unprobeable_ack_reason is not None:
            stale_acks.append(q)
        if not q.branches:
            branchless += 1
            continue
        _append_query_term(lines, q, show_missing=show_missing, resolved=resolved)

    _append_term_sections(lines, unprobeable, stale_acks, probe_errors, resolved)
    total = sum(q.total_count for q in queries)
    covered = sum(q.covered_count for q in queries)
    pct_str = "n/a" if total == 0 else f"{(covered / total) * 100.0:.1f}%"
    unack_n = sum(1 for q in unprobeable if not q.unprobeable_ack_reason)
    unp_label = (
        f"{len(unprobeable)} unprobeable [{unack_n} unacknowledged]"
        if unprobeable
        else "0 unprobeable"
    )
    lines.append(
        f"TOTAL: {covered}/{total} branches ({pct_str}) across {len(queries)} queries "
        f"({branchless} branchless, {unp_label}, {len(probe_errors)} probe errors)"
    )
    return "\n".join(lines)


def _group_by_file_line(
    queries: Sequence[SqlQueryCoverage], base_dir: Path
) -> dict[str, dict[int, list[SqlQueryCoverage]]]:
    by_file: dict[str, dict[int, list[SqlQueryCoverage]]] = defaultdict(lambda: defaultdict(list))
    for q in queries:
        if not q.branches or not q.callsites:
            continue
        primary = q.callsites[0]
        rel = _normalize_path_posix(primary.file, base_dir)
        by_file[rel][primary.line].append(q)
    return by_file


def _group_decisions(q: SqlQueryCoverage) -> list[list[tuple[int, SqlBranch]]]:
    grouped: dict[int, list[tuple[int, SqlBranch]]] = defaultdict(list)
    for idx, b in enumerate(q.branches):
        grouped[b.decision_id].append((idx, b))
    return [grouped[did] for did in sorted(grouped)]


def _lcov_decision_records(
    lineno: int,
    block: int,
    q: SqlQueryCoverage,
    dec: list[tuple[int, SqlBranch]],
    out: list[str],
) -> tuple[int, int]:
    brh = 0
    for arm_idx, (br_idx, _b) in enumerate(dec):
        if q.executions == 0:
            out.append(f"BRDA:{lineno},{block},{arm_idx},-")
        else:
            cnt = _branch_hit_count(q, br_idx)
            brh += 1 if cnt > 0 else 0
            out.append(f"BRDA:{lineno},{block},{arm_idx},{cnt}")
    return len(dec), brh


def _lcov_line_records(
    lineno: int, line_qs: list[SqlQueryCoverage], out: list[str]
) -> tuple[int, int, int]:
    execs = sum(q.executions for q in line_qs)
    out.append(f"DA:{lineno},{execs}")
    brf = brh = block = 0
    for q in line_qs:
        for dec in _group_decisions(q):
            d_brf, d_brh = _lcov_decision_records(lineno, block, q, dec, out)
            brf += d_brf
            brh += d_brh
            block += 1
    return (1 if execs > 0 else 0), brf, brh


def render_lcov(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    base_dir: Path | None = None,
    root: str | None = None,
) -> str:
    resolved = _resolve_base_dir(base_dir, root)
    by_file = _group_by_file_line(queries, resolved)
    if not by_file:
        return ""
    out: list[str] = []
    for rel_file in sorted(by_file):
        out.extend(("TN:", f"SF:{rel_file}"))
        lines_map = by_file[rel_file]
        lf = lh = brf = brh = 0
        for lineno in sorted(lines_map):
            lf += 1
            hit_inc, line_brf, line_brh = _lcov_line_records(lineno, lines_map[lineno], out)
            lh += hit_inc
            brf += line_brf
            brh += line_brh
        out.extend((f"LF:{lf}", f"LH:{lh}", f"BRF:{brf}", f"BRH:{brh}", "end_of_record"))
    return "\n".join(out) + "\n"


def _cobertura_rate(covered: int, total: int) -> str:
    if total <= 0 or covered >= total:
        return "1"
    if covered <= 0:
        return "0"
    rate = covered / total
    clamped = min(max(rate, 0.0001), 0.9999)
    return f"{clamped:.4f}".rstrip("0").rstrip(".")


def _cobertura_line_xml(lineno: int, line_qs: list[SqlQueryCoverage]) -> tuple[str, int, int, int]:
    hits = sum(q.executions for q in line_qs)
    conds: list[str] = []
    line_br_cov = line_br_tot = block = 0
    for q in line_qs:
        for dec in _group_decisions(q):
            d_tot = len(dec)
            d_cov = sum(1 for br_idx, _ in dec if (q.hit_mask >> br_idx) & 1)
            line_br_tot += d_tot
            line_br_cov += d_cov
            ctype = "jump" if d_tot <= 2 else "switch"
            cpct = (d_cov * 100) // d_tot if d_tot else 100
            conds.append(
                f'            <condition number="{block}" type="{ctype}" coverage="{cpct}%"/>'
            )
            block += 1
    lpct = (line_br_cov * 100) // line_br_tot if line_br_tot else 100
    xml_lines = [
        f'          <line number="{lineno}" hits="{hits}" branch="true" '
        f'condition-coverage="{lpct}% ({line_br_cov}/{line_br_tot})">',
        "          <conditions>",
        *conds,
        "          </conditions>",
        "          </line>",
    ]
    return "\n".join(xml_lines), (1 if hits > 0 else 0), line_br_cov, line_br_tot


def _cobertura_class_xml(
    rel: str, lines_map: dict[int, list[SqlQueryCoverage]]
) -> tuple[str, int, int, int, int]:
    c_lc = c_lv = c_bc = c_bv = 0
    line_xmls: list[str] = []
    for lineno in sorted(lines_map):
        lxml, lhit, bc, bv = _cobertura_line_xml(lineno, lines_map[lineno])
        line_xmls.append(lxml)
        c_lv += 1
        c_lc += lhit
        c_bc += bc
        c_bv += bv
    esc_rel = _quote_xml_attr(rel)
    esc_name = _quote_xml_attr(Path(rel).name)
    body = "\n".join(line_xmls)
    block = (
        f"        <class name={esc_name} filename={esc_rel} "
        f'line-rate="{_cobertura_rate(c_lc, c_lv)}" '
        f'branch-rate="{_cobertura_rate(c_bc, c_bv)}" complexity="0">\n'
        "          <methods/>\n"
        f"          <lines>\n{body}\n          </lines>\n"
        "        </class>"
    )
    return block, c_lc, c_lv, c_bc, c_bv


def render_cobertura(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    base_dir: Path | None = None,
    root: str | None = None,
    timestamp: int | None = None,
) -> str:
    resolved = _resolve_base_dir(base_dir, root)
    by_file = _group_by_file_line(queries, resolved)
    ts = int(time.time()) if timestamp is None else timestamp
    pkg_files: dict[str, list[str]] = defaultdict(list)
    for rel in sorted(by_file):
        parent = Path(rel).parent.as_posix()
        pkg = "." if parent in ("", ".") else parent.replace("/", ".")
        pkg_files[pkg].append(rel)

    tot_lc = tot_lv = tot_bc = tot_bv = 0
    pkg_blocks: list[str] = []
    for pkg_name in sorted(pkg_files):
        p_lc = p_lv = p_bc = p_bv = 0
        cls_blocks: list[str] = []
        for rel in pkg_files[pkg_name]:
            cls_xml, c_lc, c_lv, c_bc, c_bv = _cobertura_class_xml(rel, by_file[rel])
            cls_blocks.append(cls_xml)
            p_lc += c_lc
            p_lv += c_lv
            p_bc += c_bc
            p_bv += c_bv
        tot_lc += p_lc
        tot_lv += p_lv
        tot_bc += p_bc
        tot_bv += p_bv
        esc_pkg = _quote_xml_attr(pkg_name)
        joined_cls = "\n".join(cls_blocks)
        pkg_blocks.append(
            f'    <package name={esc_pkg} line-rate="{_cobertura_rate(p_lc, p_lv)}" '
            f'branch-rate="{_cobertura_rate(p_bc, p_bv)}" complexity="0">\n'
            f"      <classes>\n{joined_cls}\n      </classes>\n"
            "    </package>"
        )

    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE coverage SYSTEM "http://cobertura.sourceforge.net/xml/coverage-04.dtd">\n'
        f'<coverage version="1.0" timestamp="{ts}" '
        f'lines-valid="{tot_lv}" lines-covered="{tot_lc}" '
        f'line-rate="{_cobertura_rate(tot_lc, tot_lv)}" '
        f'branches-valid="{tot_bv}" branches-covered="{tot_bc}" '
        f'branch-rate="{_cobertura_rate(tot_bc, tot_bv)}" complexity="0">\n'
        "  <sources>\n    <source>.</source>\n  </sources>\n"
        "  <packages>\n"
    )
    body = "\n".join(pkg_blocks) + ("\n" if pkg_blocks else "")
    return f"{header}{body}  </packages>\n</coverage>\n"


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def _cq_item(
    *, description: str, check_name: str, fingerprint: str, severity: str, path: str, line: int
) -> dict[str, object]:
    return {
        "description": description,
        "check_name": check_name,
        "fingerprint": fingerprint,
        "severity": severity,
        "location": {"path": path, "lines": {"begin": line}},
    }


def render_codequality(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    base_dir: Path | None = None,
    root: str | None = None,
) -> str:
    resolved = _resolve_base_dir(base_dir, root)
    items: list[dict[str, object]] = []
    for q in queries:
        if not q.callsites:
            continue
        primary = q.callsites[0]
        rel = _normalize_path_posix(primary.file, resolved)
        if q.unprobeable_reason is not None:
            if not q.unprobeable_ack_reason:
                items.append(
                    _cq_item(
                        description=(
                            f"Unacknowledged unprobeable SQL query ({q.unprobeable_reason}); "
                            "refactor or call .allow_unprobeable(reason=...)."
                        ),
                        check_name="pgdorm.sql_coverage.unprobeable",
                        fingerprint=_fingerprint("unp", q.shape_hash, rel, str(primary.line)),
                        severity="major",
                        path=rel,
                        line=primary.line,
                    )
                )
            continue
        if q.unprobeable_ack_reason is not None:
            items.append(
                _cq_item(
                    description=(
                        f"Stale .allow_unprobeable(reason={q.unprobeable_ack_reason!r}) "
                        "on now-probeable SQL query."
                    ),
                    check_name="pgdorm.sql_coverage.stale_unprobeable_ack",
                    fingerprint=_fingerprint("stale", q.shape_hash, rel, str(primary.line)),
                    severity="minor",
                    path=rel,
                    line=primary.line,
                )
            )
        for b in q.missed_branches:
            diag = _decision_diagnosis(q, b)
            suffix = f" ({diag})" if diag else ""
            items.append(
                _cq_item(
                    description=(
                        f"Untested SQL branch ({b.kind.value}:{b.outcome}): "
                        f"{b.sql_fragment}{suffix}"
                    ),
                    check_name=f"pgdorm.sql_coverage.{b.kind.value}",
                    fingerprint=_fingerprint(
                        "br", q.shape_hash, b.branch_id, rel, str(primary.line)
                    ),
                    severity="minor",
                    path=rel,
                    line=primary.line,
                )
            )
    return json.dumps(items, indent=2)


def _append_probe_query(lines: list[str], idx: int, q: SqlQueryCoverage, resolved: Path) -> None:
    tag_part = f" op_tag={q.op_tag}" if q.op_tag else ""
    lines.append(f"\n-- == query {idx} shape_hash={q.shape_hash}{tag_part} ==")
    if q.callsites:
        lines.append(f"-- callsite: {_format_callsite(q.callsites[0], resolved)}")
    lines.extend(f"-- {sql_line}" if sql_line else "--" for sql_line in q.sql.splitlines())
    for b_idx, b in enumerate(q.branches):
        status = f"HIT x{_branch_hit_count(q, b_idx)}" if (q.hit_mask >> b_idx) & 1 else "MISS"
        lines.append(f"-- [{status}] {b.kind.value}:{b.outcome} — {b.sql_fragment}")
    if q.unprobeable_reason is not None:
        lines.append(f"-- (unprobeable: {q.unprobeable_reason})")
    for note in q.probe_notes:
        lines.append(f"-- (note: {note})")
    if q.probe_sql is not None:
        lines.append(q.probe_sql)
    elif q.unprobeable_reason is None:
        lines.append("-- (no SQL probe: result-derived or branchless)")


def render_probes_sql(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    base_dir: Path | None = None,
    root: str | None = None,
) -> str:
    resolved = _resolve_base_dir(base_dir, root)
    total = sum(q.total_count for q in queries)
    covered = sum(q.covered_count for q in queries)
    pct_str = "n/a" if total == 0 else f"{(covered / total) * 100.0:.1f}%"
    lines = [f"-- pgdorm SQL Branch Coverage Probes ({covered}/{total} branches, {pct_str})"]
    for idx, q in enumerate(queries, start=1):
        _append_probe_query(lines, idx, q, resolved)
    return "\n".join(lines) + "\n"


def render_query_manifest(
    queries: tuple[SqlQueryCoverage, ...],
    *,
    base_dir: Path | None = None,
    root: str | None = None,
) -> str:
    """Render deterministic JSON query manifest for cross-release `Describe` verification."""
    resolved = _resolve_base_dir(base_dir, root)
    items: list[dict[str, object]] = []
    for q in sorted(queries, key=lambda item: (item.shape_hash, item.sql)):
        callsites = [f"{_normalize_path_posix(cs.file, resolved)}:{cs.line}" for cs in q.callsites]
        items.append(
            {
                "shape_hash": q.shape_hash,
                "sql": q.sql,
                "op_tag": q.op_tag,
                "callsites": callsites,
            }
        )
    payload: dict[str, object] = {
        "format": "pgdorm-query-manifest",
        "version": 1,
        "queries": items,
    }
    return json.dumps(payload, indent=2) + "\n"
