from dataclasses import dataclass
from pathlib import Path

from pgdorm.enums import SqlBranchKind
from pgdorm.runtime._sql_cov._export_formats import _rel_posix_path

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
    param_names: tuple[str, ...] | None = None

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


def _resolve_base_dir(base_dir: Path | str | None, report_root: str | None) -> Path:
    if base_dir is not None:
        return Path(base_dir).resolve()
    if report_root is not None:
        candidate = Path(report_root)
        if candidate.is_dir():
            return candidate.resolve()
    return Path.cwd().resolve()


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
    if q.param_names is not None:
        extras.append(("param_names", list(q.param_names)))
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


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranchDelta:
    """One SQL branch whose coverage status changed relative to a baseline report."""

    shape_hash: str
    sql: str
    op_tag: str | None
    callsites: tuple[SqlCallsite, ...]
    branch: SqlBranch

    def to_payload(self) -> dict[str, object]:
        return {
            "shape_hash": self.shape_hash,
            "op_tag": self.op_tag,
            "sql": self.sql,
            "callsites": [_callsite_to_dict(cs) for cs in self.callsites],
            "branch": _branch_to_dict(self.branch),
        }


def _delta_label(delta: SqlBranchDelta, base_dir: Path) -> str:
    if delta.callsites:
        cs = delta.callsites[0]
        return f"{_rel_posix_path(cs.file, base_dir)}:{cs.line} ({cs.function})"
    return f"op:{delta.op_tag}" if delta.op_tag else f"shape:{delta.shape_hash[:12]}"


def _format_delta_lines(
    heading: str,
    prefix: str,
    deltas: tuple[SqlBranchDelta, ...],
    base_dir: Path,
) -> list[str]:
    if not deltas:
        return []
    lines = [f"{heading} ({len(deltas)}):"]
    for d in deltas:
        loc = _delta_label(d, base_dir)
        lines.append(
            f"  {prefix} {loc} {d.branch.kind.value}:{d.branch.outcome} — {d.branch.sql_fragment}"
        )
    return lines


def _format_query_delta_lines(
    heading: str,
    prefix: str,
    queries: tuple[SqlQueryCoverage, ...],
    base_dir: Path,
) -> list[str]:
    if not queries:
        return []
    lines = [f"{heading} ({len(queries)}):"]
    for q in queries:
        lines.append(
            f"  {prefix} {_query_label(q, base_dir)}: "
            f"{q.covered_count}/{q.total_count} ({q.coverage_pct:.1f}%)"
        )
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
