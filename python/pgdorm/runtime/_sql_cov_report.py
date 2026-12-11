import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pgdorm.enums import SqlBranchKind

_SCHEMA_VERSION = 1


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCallsite:
    """Source location where a SQL query was defined or executed."""

    file: str
    line: int
    function: str
    is_definition: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranch:
    """Static structural branch point extracted from a compiled PostgreSQL AST."""

    branch_id: str
    kind: SqlBranchKind
    outcome: str
    sql_fragment: str
    description: str
    decision_id: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlQueryCoverage:
    """Aggregated structural branch coverage for one SQL query shape."""

    shape_hash: str
    sql: str
    op_tag: str | None = None
    callsites: tuple[SqlCallsite, ...] = ()
    branches: tuple[SqlBranch, ...] = ()
    hit_mask: int = 0
    hit_counts: tuple[int, ...] = ()
    executions: int = 0
    unprobeable_reason: str | None = None
    unprobeable_ack_reason: str | None = None
    probe_errors: tuple[str, ...] = ()
    probe_sql: str | None = None
    probe_timing: str | None = None

    @property
    def is_probeable(self) -> bool:
        return self.unprobeable_reason is None

    @property
    def total_count(self) -> int:
        if self.unprobeable_reason is not None:
            return 0
        return len(self.branches)

    @property
    def covered_count(self) -> int:
        total = self.total_count
        if total == 0:
            return 0
        valid_mask = (1 << total) - 1
        return (self.hit_mask & valid_mask).bit_count()

    @property
    def covered_branches(self) -> tuple[SqlBranch, ...]:
        if self.unprobeable_reason is not None:
            return ()
        return tuple(b for i, b in enumerate(self.branches) if (self.hit_mask >> i) & 1)

    @property
    def missed_branches(self) -> tuple[SqlBranch, ...]:
        if self.unprobeable_reason is not None:
            return ()
        return tuple(b for i, b in enumerate(self.branches) if not ((self.hit_mask >> i) & 1))

    @property
    def coverage_pct(self) -> float:
        total = self.total_count
        if total == 0:
            return 100.0
        return (self.covered_count / total) * 100.0


def _canonicalize_callsites(callsites: Iterable[SqlCallsite]) -> tuple[SqlCallsite, ...]:
    by_loc: dict[tuple[str, int, str], SqlCallsite] = {}
    for cs in callsites:
        key = (cs.file, cs.line, cs.function)
        existing = by_loc.get(key)
        if existing is None or (cs.is_definition and not existing.is_definition):
            by_loc[key] = cs
    return tuple(
        sorted(by_loc.values(), key=lambda c: (not c.is_definition, c.file, c.line, c.function))
    )


def _merge_opt_str(left: str | None, right: str | None) -> str | None:
    if left is None:
        return right
    if right is None:
        return left
    return min(left, right)


def _merge_ack_reason(left: str | None, right: str | None) -> str | None:
    if left is None or right is None:
        return None
    return min(left, right)


def _query_sort_key(q: SqlQueryCoverage) -> tuple[str, int, str]:
    if q.callsites:
        first = q.callsites[0]
        return (first.file, first.line, q.shape_hash)
    return ("", 0, q.shape_hash)


def _merge_hit_counts(
    left: tuple[int, ...], right: tuple[int, ...], branch_count: int
) -> tuple[int, ...]:
    if branch_count == 0:
        return ()
    return tuple(
        (left[i] if i < len(left) else 0) + (right[i] if i < len(right) else 0)
        for i in range(branch_count)
    )


def _merge_query(left: SqlQueryCoverage, right: SqlQueryCoverage) -> SqlQueryCoverage:
    if (left.unprobeable_reason is None) != (right.unprobeable_reason is None):
        raise ValueError(
            f"Cannot merge probeable and unprobeable coverage for shape {left.shape_hash!r}"
        )
    if tuple(b.branch_id for b in left.branches) != tuple(b.branch_id for b in right.branches):
        raise ValueError(
            f"Cannot merge incompatible branches for shape {left.shape_hash!r}: "
            f"{len(left.branches)} vs {len(right.branches)} branches"
        )
    branches = left.branches
    return replace(
        left,
        op_tag=_merge_opt_str(left.op_tag, right.op_tag),
        callsites=_canonicalize_callsites((*left.callsites, *right.callsites)),
        branches=branches,
        hit_mask=left.hit_mask | right.hit_mask,
        hit_counts=_merge_hit_counts(left.hit_counts, right.hit_counts, len(branches)),
        executions=left.executions + right.executions,
        unprobeable_reason=left.unprobeable_reason,
        unprobeable_ack_reason=_merge_ack_reason(
            left.unprobeable_ack_reason, right.unprobeable_ack_reason
        ),
        probe_errors=tuple(sorted({*left.probe_errors, *right.probe_errors})),
        probe_sql=_merge_opt_str(left.probe_sql, right.probe_sql),
        probe_timing=_merge_opt_str(left.probe_timing, right.probe_timing),
    )


def _merge_queries(queries: Iterable[SqlQueryCoverage]) -> tuple[SqlQueryCoverage, ...]:
    by_hash: dict[str, SqlQueryCoverage] = {}
    for q in queries:
        existing = by_hash.get(q.shape_hash)
        by_hash[q.shape_hash] = q if existing is None else _merge_query(existing, q)
    return tuple(sorted(by_hash.values(), key=_query_sort_key))


def _resolve_base_dir(base_dir: Path | str | None, report_root: str | None) -> Path:
    if base_dir is not None:
        return Path(base_dir).resolve()
    if report_root is not None:
        candidate = Path(report_root)
        if candidate.is_dir():
            return candidate.resolve()
    return Path.cwd().resolve()


def _rel_posix_path(file_path: str, base_dir: Path) -> str:
    raw = file_path.replace("\\", "/")
    p = Path(raw)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(base_dir).as_posix()
    except ValueError:
        return p.as_posix()


def _query_label(q: SqlQueryCoverage, base_dir: Path) -> str:
    if q.callsites:
        cs = q.callsites[0]
        loc = f"{_rel_posix_path(cs.file, base_dir)}:{cs.line} ({cs.function})"
        return f"{loc} [{q.op_tag}]" if q.op_tag else loc
    return f"[{q.op_tag}] ({q.shape_hash[:8]})" if q.op_tag else q.shape_hash[:12]


def _format_missed_lines(q: SqlQueryCoverage) -> list[str]:
    return [
        f"    MISS {b.kind.value}:{b.outcome} — {b.sql_fragment} ({b.description})"
        for b in q.missed_branches
    ]


def _format_unprobeable_section(queries: tuple[SqlQueryCoverage, ...], base_dir: Path) -> list[str]:
    if not queries:
        return []
    lines = ["", f"Unprobeable queries ({len(queries)}):"]
    for q in queries:
        status = (
            f"SKIP (ack: {q.unprobeable_ack_reason})"
            if q.unprobeable_ack_reason is not None
            else "SKIP (UNACKNOWLEDGED)"
        )
        lines.append(f"  {status} {_query_label(q, base_dir)} — {q.unprobeable_reason}")
    return lines


def _format_stale_ack_section(queries: tuple[SqlQueryCoverage, ...], base_dir: Path) -> list[str]:
    if not queries:
        return []
    lines = ["", f"Note: stale .allow_unprobeable(...) acknowledgments ({len(queries)}):"]
    for q in queries:
        lines.append(
            f"  STALE_ACK {_query_label(q, base_dir)} — "
            f"query is now probeable (ack: {q.unprobeable_ack_reason})"
        )
    return lines


def _format_probe_error_section(queries: tuple[SqlQueryCoverage, ...], base_dir: Path) -> list[str]:
    if not queries:
        return []
    lines = ["", f"Probe errors ({len(queries)}):"]
    for q in queries:
        for err in q.probe_errors:
            lines.append(f"  ERROR {_query_label(q, base_dir)} — {err}")
    return lines


def _group_decisions(q: SqlQueryCoverage) -> list[list[tuple[SqlBranch, int, bool]]]:
    groups: dict[int, list[tuple[SqlBranch, int, bool]]] = {}
    for idx, branch in enumerate(q.branches):
        is_hit = bool((q.hit_mask >> idx) & 1)
        count = q.hit_counts[idx] if idx < len(q.hit_counts) else (1 if is_hit else 0)
        groups.setdefault(branch.decision_id, []).append((branch, count, is_hit))
    return list(groups.values())


def _decision_diagnosis(decision: Sequence[tuple[SqlBranch, int, bool]]) -> str:
    hit_outcomes = [b.outcome for b, _, is_hit in decision if is_hit]
    if not hit_outcomes:
        return "never evaluated"
    if len(hit_outcomes) == 1:
        return f"always {hit_outcomes[0]}"
    return ""


def _group_queries_by_file(
    queries: tuple[SqlQueryCoverage, ...],
    base_dir: Path,
) -> dict[str, list[tuple[SqlCallsite, SqlQueryCoverage]]]:
    by_file: dict[str, list[tuple[SqlCallsite, SqlQueryCoverage]]] = {}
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
    decision: Sequence[tuple[SqlBranch, int, bool]],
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
    line_queries: Sequence[SqlQueryCoverage],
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
    entries: Sequence[tuple[SqlCallsite, SqlQueryCoverage]],
) -> list[str]:
    by_line: dict[int, list[SqlQueryCoverage]] = {}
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
    line_queries: Sequence[SqlQueryCoverage],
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
    entries: Sequence[tuple[SqlCallsite, SqlQueryCoverage]],
) -> tuple[ET.Element, int, int, int, int]:
    by_line: dict[int, list[SqlQueryCoverage]] = {}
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
    entries: Sequence[tuple[SqlCallsite, SqlQueryCoverage]],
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
    by_func: dict[str, list[tuple[SqlCallsite, SqlQueryCoverage]]] = {}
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
    entries: Sequence[tuple[SqlCallsite, SqlQueryCoverage]],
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
    queries: tuple[SqlQueryCoverage, ...],
    base_dir: Path,
) -> list[dict[str, object]]:
    items: list[tuple[str, int, str, SqlQueryCoverage]] = []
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


def _callsite_to_dict(cs: SqlCallsite) -> dict[str, object]:
    if cs.is_definition:
        return {"file": cs.file, "line": cs.line, "function": cs.function, "is_definition": True}
    return {"file": cs.file, "line": cs.line, "function": cs.function}


def _branch_to_dict(branch: SqlBranch) -> dict[str, object]:
    return {
        "branch_id": branch.branch_id,
        "kind": branch.kind.value,
        "outcome": branch.outcome,
        "sql_fragment": branch.sql_fragment,
        "description": branch.description,
        "decision_id": branch.decision_id,
    }


def _query_to_dict(q: SqlQueryCoverage) -> dict[str, object]:
    extras: list[tuple[str, object]] = []
    if q.probe_sql is not None:
        extras.append(("probe_sql", q.probe_sql))
    if q.probe_timing is not None:
        extras.append(("probe_timing", q.probe_timing))
    return {
        "shape_hash": q.shape_hash,
        "sql": q.sql,
        "op_tag": q.op_tag,
        "callsites": [_callsite_to_dict(cs) for cs in q.callsites],
        "branches": [_branch_to_dict(b) for b in q.branches],
        "hit_mask_hex": format(q.hit_mask, "x"),
        "hit_counts": list(q.hit_counts),
        "executions": q.executions,
        "unprobeable_reason": q.unprobeable_reason,
        "unprobeable_ack_reason": q.unprobeable_ack_reason,
        "probe_errors": list(q.probe_errors),
        "covered_count": q.covered_count,
        "total_count": q.total_count,
        "coverage_pct": q.coverage_pct,
        **dict(extras),
    }


def _require_str(mapping: Mapping[str, object], key: str) -> str:
    val = mapping.get(key)
    if not isinstance(val, str):
        raise TypeError(f"Expected string for {key!r}, got {type(val).__name__}")
    return val


def _require_opt_str(mapping: Mapping[str, object], key: str) -> str | None:
    val = mapping.get(key)
    if val is not None and not isinstance(val, str):
        raise TypeError(f"Expected str | None for {key!r}, got {type(val).__name__}")
    return val


def _require_opt_nonempty_str(mapping: Mapping[str, object], key: str) -> str | None:
    val = _require_opt_str(mapping, key)
    if val is None:
        return None
    trimmed = val.strip()
    if not trimmed:
        raise ValueError(f"{key!r} must be a non-empty string or null")
    return trimmed


def _require_int(mapping: Mapping[str, object], key: str) -> int:
    val = mapping.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for {key!r}, got {type(val).__name__}")
    return val


def _require_opt_int(mapping: Mapping[str, object], key: str, *, default: int = 0) -> int:
    val = mapping.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for {key!r}, got {type(val).__name__}")
    return val


def _require_opt_bool(mapping: Mapping[str, object], key: str, *, default: bool = False) -> bool:
    val = mapping.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise TypeError(f"Expected bool for {key!r}, got {type(val).__name__}")
    return val


def _require_mapping_list(mapping: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    raw = mapping.get(key, ())
    if not isinstance(raw, list | tuple):
        raise TypeError(f"Expected list for {key!r}, got {type(raw).__name__}")
    out: list[Mapping[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise TypeError(f"Expected object inside {key!r}, got {type(item).__name__}")
        out.append(item)
    return out


def _require_int_tuple(mapping: Mapping[str, object], key: str) -> tuple[int, ...]:
    raw = mapping.get(key, ())
    if not isinstance(raw, list | tuple):
        raise TypeError(f"Expected list[int] for {key!r}, got {type(raw).__name__}")
    out: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise TypeError(f"Expected int inside {key!r}, got {type(item).__name__}")
        out.append(item)
    return tuple(out)


def _require_str_tuple(mapping: Mapping[str, object], key: str) -> tuple[str, ...]:
    raw = mapping.get(key, ())
    if not isinstance(raw, list | tuple):
        raise TypeError(f"Expected list[str] for {key!r}, got {type(raw).__name__}")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError(f"Expected str inside {key!r}, got {type(item).__name__}")
        out.append(item)
    return tuple(out)


def _parse_callsite(item: Mapping[str, object]) -> SqlCallsite:
    return SqlCallsite(
        file=_require_str(item, "file"),
        line=_require_int(item, "line"),
        function=_require_str(item, "function"),
        is_definition=_require_opt_bool(item, "is_definition", default=False),
    )


def _parse_branch(item: Mapping[str, object]) -> SqlBranch:
    decision_id = _require_opt_int(item, "decision_id", default=0)
    if decision_id < 0:
        raise ValueError(f"decision_id must be non-negative, got {decision_id}")
    return SqlBranch(
        branch_id=_require_str(item, "branch_id"),
        kind=SqlBranchKind(_require_str(item, "kind")),
        outcome=_require_str(item, "outcome"),
        sql_fragment=_require_str(item, "sql_fragment"),
        description=_require_str(item, "description"),
        decision_id=decision_id,
    )


def _parse_query(item: Mapping[str, object]) -> SqlQueryCoverage:
    mask_hex = _require_str(item, "hit_mask_hex")
    hit_mask = int(mask_hex, 16) if mask_hex else 0
    if hit_mask < 0:
        raise ValueError(f"hit_mask_hex must be non-negative, got {mask_hex!r}")
    branches = tuple(_parse_branch(b) for b in _require_mapping_list(item, "branches"))
    if item.get("hit_counts") is None:
        hit_counts = tuple(0 for _ in branches)
    else:
        hit_counts = _require_int_tuple(item, "hit_counts")
        if len(hit_counts) != len(branches):
            raise ValueError(
                f"hit_counts length ({len(hit_counts)}) does not match branches ({len(branches)})"
            )
        if any(c < 0 for c in hit_counts):
            raise ValueError("hit_counts entries must be non-negative")
    executions = _require_int(item, "executions")
    if executions < 0:
        raise ValueError(f"executions must be non-negative, got {executions}")
    callsites = _canonicalize_callsites(
        _parse_callsite(cs) for cs in _require_mapping_list(item, "callsites")
    )
    return SqlQueryCoverage(
        shape_hash=_require_str(item, "shape_hash"),
        sql=_require_str(item, "sql"),
        op_tag=_require_opt_str(item, "op_tag"),
        callsites=callsites,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=executions,
        unprobeable_reason=_require_opt_nonempty_str(item, "unprobeable_reason"),
        unprobeable_ack_reason=_require_opt_nonempty_str(item, "unprobeable_ack_reason"),
        probe_errors=tuple(sorted(set(_require_str_tuple(item, "probe_errors")))),
        probe_sql=_require_opt_str(item, "probe_sql"),
        probe_timing=_require_opt_str(item, "probe_timing"),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageReport:
    """Immutable structural SQL branch coverage report across executed queries."""

    queries: tuple[SqlQueryCoverage, ...] = ()
    root: str | None = None

    @property
    def total_branches(self) -> int:
        return sum(q.total_count for q in self.queries if q.unprobeable_reason is None)

    @property
    def covered_branches(self) -> int:
        return sum(q.covered_count for q in self.queries if q.unprobeable_reason is None)

    @property
    def missed_branches(self) -> int:
        return self.total_branches - self.covered_branches

    @property
    def coverage_pct(self) -> float:
        total = self.total_branches
        if total == 0:
            return 100.0
        return (self.covered_branches / total) * 100.0

    @property
    def unprobeable_queries(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(q for q in self.queries if q.unprobeable_reason is not None)

    @property
    def acknowledged_unprobeable_queries(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(
            q
            for q in self.queries
            if q.unprobeable_reason is not None and q.unprobeable_ack_reason is not None
        )

    @property
    def unacknowledged_unprobeable_queries(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(
            q
            for q in self.queries
            if q.unprobeable_reason is not None and q.unprobeable_ack_reason is None
        )

    @property
    def stale_unprobeable_acks(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(
            q
            for q in self.queries
            if q.unprobeable_reason is None and q.unprobeable_ack_reason is not None
        )

    @property
    def probe_error_queries(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(q for q in self.queries if q.probe_errors)

    def merge(self, other: SqlCoverageReport) -> SqlCoverageReport:
        return SqlCoverageReport(
            queries=_merge_queries((*self.queries, *other.queries)),
            root=_merge_opt_str(self.root, other.root),
        )

    def assert_min_coverage(self, min_pct: float = 100.0) -> None:
        if not (0.0 <= min_pct <= 100.0):
            raise ValueError(f"min_pct must be between 0.0 and 100.0, got {min_pct}")
        if min_pct > 0.0 and self.total_branches == 0:
            raise AssertionError(
                f"SQL branch coverage has 0/0 coverable branches (required >= {min_pct:.1f}%)"
            )
        if self.coverage_pct < min_pct:
            raise AssertionError(
                f"SQL branch coverage {self.coverage_pct:.1f}% "
                f"({self.covered_branches}/{self.total_branches}) is below required "
                f"{min_pct:.1f}%\n{self.format_term(show_missing=True)}"
            )

    def format_term(self, *, show_missing: bool = True, base_dir: Path | str | None = None) -> str:
        resolved = _resolve_base_dir(base_dir, self.root)
        lines: list[str] = ["pgdorm SQL Branch Coverage"]
        branchless = 0
        for q in self.queries:
            if q.unprobeable_reason is not None:
                continue
            if q.total_count == 0:
                branchless += 1
                continue
            lines.append(
                f"  {_query_label(q, resolved)}: {q.covered_count}/{q.total_count} "
                f"({q.coverage_pct:.1f}%) [{q.executions} execs]"
            )
            if show_missing and q.missed_branches:
                lines.extend(_format_missed_lines(q))
        unprobeable = self.unprobeable_queries
        unack_count = len(self.unacknowledged_unprobeable_queries)
        probe_errs = self.probe_error_queries
        lines.extend(_format_unprobeable_section(unprobeable, resolved))
        lines.extend(_format_stale_ack_section(self.stale_unprobeable_acks, resolved))
        lines.extend(_format_probe_error_section(probe_errs, resolved))
        unprobeable_part = (
            f"{len(unprobeable)} unprobeable [{unack_count} unacknowledged]"
            if unprobeable
            else "0 unprobeable"
        )
        lines.append(
            f"TOTAL: {self.covered_branches}/{self.total_branches} branches "
            f"({self.coverage_pct:.1f}%) across {len(self.queries)} queries "
            f"({branchless} branchless, {unprobeable_part}, "
            f"{len(probe_errs)} probe errors)"
        )
        return "\n".join(lines)

    def to_lcov(self, *, base_dir: Path | str | None = None) -> str:
        """Render a standard LCOV tracefile (`SF`/`DA`/`BRDA`/`BRF`/`BRH`/`LF`/`LH`)."""
        resolved = _resolve_base_dir(base_dir, self.root)
        by_file = _group_queries_by_file(self.queries, resolved)
        if not by_file:
            return ""
        lines: list[str] = []
        for rel_path, entries in by_file.items():
            lines.extend(_format_lcov_file(rel_path, entries))
        return "\n".join(lines) + "\n"

    def to_cobertura(self, *, base_dir: Path | str | None = None, timestamp: int = 0) -> str:
        """Render a strict `coverage-04.dtd` Cobertura XML report."""
        resolved = _resolve_base_dir(base_dir, self.root)
        by_file = _group_queries_by_file(self.queries, resolved)
        by_pkg: dict[str, list[tuple[str, list[tuple[SqlCallsite, SqlQueryCoverage]]]]] = {}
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

    def to_codequality(self, *, base_dir: Path | str | None = None, indent: int = 2) -> str:
        """Render a GitLab Free Code Quality JSON array for inline MR diff annotations."""
        resolved = _resolve_base_dir(base_dir, self.root)
        by_file = _group_queries_by_file(self.queries, resolved)
        findings: list[dict[str, object]] = []
        for rel_path, entries in by_file.items():
            findings.extend(_build_codequality_findings(rel_path, entries))
        findings.extend(_build_unprobeable_codequality_findings(self.queries, resolved))
        return json.dumps(findings, indent=indent)

    def to_probes_sql(self, *, base_dir: Path | str | None = None) -> str:
        """Render a deterministic, auditable SQL file listing every query and its coverage probe."""
        resolved = _resolve_base_dir(base_dir, self.root)
        ordered = sorted(self.queries, key=_query_sort_key)
        lines: list[str] = [
            f"-- pgdorm SQL Branch Coverage Probes "
            f"({self.covered_branches}/{self.total_branches} branches, {self.coverage_pct:.1f}%)",
        ]
        for idx, q in enumerate(ordered, start=1):
            lines.append("")
            lines.extend(_format_probe_sql_entry(idx, q, resolved))
        return "\n".join(lines) + "\n"

    def to_payload(self) -> dict[str, object]:
        unprobeable = self.unprobeable_queries
        ack_unprobeable = self.acknowledged_unprobeable_queries
        unack_unprobeable = self.unacknowledged_unprobeable_queries
        probe_errs = self.probe_error_queries
        branchless = sum(
            1 for q in self.queries if q.unprobeable_reason is None and q.total_count == 0
        )
        return {
            "schema_version": _SCHEMA_VERSION,
            "root": self.root,
            "summary": {
                "total_branches": self.total_branches,
                "covered_branches": self.covered_branches,
                "missed_branches": self.missed_branches,
                "coverage_pct": self.coverage_pct,
                "total_queries": len(self.queries),
                "branchless_queries": branchless,
                "unprobeable_queries": len(unprobeable),
                "acknowledged_unprobeable_queries": len(ack_unprobeable),
                "unacknowledged_unprobeable_queries": len(unack_unprobeable),
                "probe_error_queries": len(probe_errs),
            },
            "queries": [_query_to_dict(q) for q in self.queries],
            "unprobeable_queries": [
                {
                    "shape_hash": q.shape_hash,
                    "op_tag": q.op_tag,
                    "reason": q.unprobeable_reason,
                    "ack_reason": q.unprobeable_ack_reason,
                    "sql": q.sql,
                    "callsites": [_callsite_to_dict(cs) for cs in q.callsites],
                }
                for q in unprobeable
            ],
            "probe_error_queries": [
                {
                    "shape_hash": q.shape_hash,
                    "op_tag": q.op_tag,
                    "errors": list(q.probe_errors),
                    "sql": q.sql,
                    "callsites": [_callsite_to_dict(cs) for cs in q.callsites],
                }
                for q in probe_errs
            ],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_payload(), indent=indent)

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> SqlCoverageReport:
        if "schema_version" not in payload:
            raise ValueError(
                f"Missing required 'schema_version' in SqlCoverageReport payload "
                f"(expected {_SCHEMA_VERSION})"
            )
        version = payload.get("schema_version")
        if isinstance(version, bool) or version != _SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported SqlCoverageReport schema_version: {version!r} "
                f"(expected {_SCHEMA_VERSION})"
            )
        if "queries" not in payload:
            raise ValueError("Missing required 'queries' key in SqlCoverageReport payload")
        root = _require_opt_str(payload, "root")
        parsed = (_parse_query(item) for item in _require_mapping_list(payload, "queries"))
        return cls(queries=_merge_queries(parsed), root=root)

    @classmethod
    def from_json(cls, raw: str) -> SqlCoverageReport:
        parsed: object = json.loads(raw)
        if not isinstance(parsed, Mapping):
            raise TypeError(f"Expected JSON object for SqlCoverageReport, got {type(parsed)}")
        return cls.from_payload(parsed)

    @classmethod
    def merge_json_files(cls, paths: Sequence[Path | str]) -> SqlCoverageReport:
        merged = cls()
        for p in paths:
            path = Path(p)
            try:
                report = cls.from_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError) as exc:
                raise ValueError(f"Failed to load SQL coverage report {path}: {exc}") from exc
            merged = merged.merge(report)
        return merged


def _format_probe_branch_line(q: SqlQueryCoverage, b_idx: int, branch: SqlBranch) -> str:
    is_hit = bool((q.hit_mask >> b_idx) & 1)
    count = q.hit_counts[b_idx] if b_idx < len(q.hit_counts) else (1 if is_hit else 0)
    tag = f"HIT x{max(count, 1)}" if is_hit else "MISS"
    return (
        f"--   [{tag}] {branch.kind.value}:{branch.outcome} — "
        f"{branch.sql_fragment} ({branch.description})"
    )


def _format_probe_sql_entry(idx: int, q: SqlQueryCoverage, base_dir: Path) -> list[str]:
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


def _parse_prefixed_report_path(
    spec: str,
    targets_by_prefix: tuple[tuple[str, list[Path]], ...],
) -> bool:
    for prefix, dest in targets_by_prefix:
        if spec.startswith(prefix):
            path_text = spec.removeprefix(prefix).strip()
            if not path_text:
                raise ValueError(f"Report spec '{prefix}<path>' requires a non-empty file path.")
            dest.append(Path(path_text))
            return True
    return False


def _write_report_files(paths: tuple[Path, ...], content: str) -> None:
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlReportTargets:
    """Parsed SQL coverage output destinations for pytest and report exporters."""

    show_term: bool = False
    show_missing: bool = False
    json_paths: tuple[Path, ...] = ()
    lcov_paths: tuple[Path, ...] = ()
    cobertura_paths: tuple[Path, ...] = ()
    codequality_paths: tuple[Path, ...] = ()
    probes_paths: tuple[Path, ...] = ()

    @property
    def needs_probe_sql(self) -> bool:
        return bool(self.probes_paths)

    @classmethod
    def parse(
        cls,
        specs: Sequence[str],
        *,
        default_term_missing: bool,
    ) -> SqlReportTargets:
        show_term = False
        show_missing = False
        json_paths: list[Path] = []
        lcov_paths: list[Path] = []
        cobertura_paths: list[Path] = []
        codequality_paths: list[Path] = []
        probes_paths: list[Path] = []
        targets_by_prefix = (
            ("json:", json_paths),
            ("lcov:", lcov_paths),
            ("cobertura:", cobertura_paths),
            ("codequality:", codequality_paths),
            ("probes:", probes_paths),
        )
        for raw in specs:
            spec = raw.strip()
            if spec == "term":
                show_term = True
            elif spec == "term-missing":
                show_term = True
                show_missing = True
            elif not _parse_prefixed_report_path(spec, targets_by_prefix):
                raise ValueError(
                    f"Invalid SQL coverage report spec: {raw!r}. "
                    "Expected 'term', 'term-missing', 'json:<path>', 'lcov:<path>', "
                    "'cobertura:<path>', 'codequality:<path>', or 'probes:<path>'."
                )
        if default_term_missing and not specs:
            show_term = True
            show_missing = True
        return cls(
            show_term=show_term,
            show_missing=show_missing,
            json_paths=tuple(json_paths),
            lcov_paths=tuple(lcov_paths),
            cobertura_paths=tuple(cobertura_paths),
            codequality_paths=tuple(codequality_paths),
            probes_paths=tuple(probes_paths),
        )

    def write_files(self, report: SqlCoverageReport, *, base_dir: Path | None = None) -> None:
        if self.json_paths:
            _write_report_files(self.json_paths, report.to_json())
        if self.lcov_paths:
            _write_report_files(self.lcov_paths, report.to_lcov(base_dir=base_dir))
        if self.cobertura_paths:
            _write_report_files(self.cobertura_paths, report.to_cobertura(base_dir=base_dir))
        if self.codequality_paths:
            _write_report_files(self.codequality_paths, report.to_codequality(base_dir=base_dir))
        if self.probes_paths:
            _write_report_files(self.probes_paths, report.to_probes_sql(base_dir=base_dir))
