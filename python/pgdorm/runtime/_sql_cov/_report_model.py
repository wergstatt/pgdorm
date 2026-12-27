"""Immutable data models and path normalization for SQL AST branch coverage reports."""

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from pgdorm.enums import SqlBranchKind


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCallsite:
    file: str
    line: int
    function: str
    is_definition: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranch:
    branch_id: str
    kind: SqlBranchKind
    outcome: str
    sql_fragment: str
    description: str
    decision_id: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlQueryCoverage:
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
        return 0 if self.unprobeable_reason is not None else len(self.branches)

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
    def covered_count(self) -> int:
        if self.unprobeable_reason is not None or not self.branches:
            return 0
        valid_bits = (1 << len(self.branches)) - 1
        return (self.hit_mask & valid_bits).bit_count()

    @property
    def coverage_pct(self) -> float:
        total = self.total_count
        if total == 0:
            return 100.0
        return (self.covered_count / total) * 100.0


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranchDelta:
    shape_hash: str
    sql: str
    op_tag: str | None
    callsites: tuple[SqlCallsite, ...]
    branch: SqlBranch


class _ReportExportProto(Protocol):
    def to_json(self) -> str: ...
    def to_lcov(self, *, base_dir: Path | str | None = None) -> str: ...
    def to_cobertura(
        self, *, base_dir: Path | str | None = None, timestamp: int | None = None
    ) -> str: ...
    def to_codequality(self, *, base_dir: Path | str | None = None) -> str: ...
    def to_probes_sql(self, *, base_dir: Path | str | None = None) -> str: ...


def _resolve_base_dir(base_dir: Path | str | None, root: str | None) -> Path:
    if base_dir is not None:
        return Path(base_dir).resolve()
    if root is not None:
        candidate = Path(root)
        if candidate.exists():
            return candidate.resolve()
    return Path.cwd().resolve()


def _normalize_path_posix(raw_file: str, base_dir: Path) -> str:
    if "\\" in raw_file and not Path(raw_file).is_absolute():
        return PurePosixPath(raw_file.replace("\\", "/")).as_posix()
    p = Path(raw_file)
    if not p.is_absolute():
        return PurePosixPath(raw_file.replace("\\", "/")).as_posix()
    try:
        rel = p.resolve().relative_to(base_dir)
    except ValueError:
        return p.resolve().as_posix()
    return rel.as_posix()


def _format_callsite(cs: SqlCallsite, base_dir: Path) -> str:
    rel = _normalize_path_posix(cs.file, base_dir)
    return f"{rel}:{cs.line} ({cs.function})"


def _format_query_label(
    shape_hash: str,
    op_tag: str | None,
    callsites: tuple[SqlCallsite, ...],
    base_dir: Path,
) -> str:
    if callsites:
        base = _format_callsite(callsites[0], base_dir)
        return f"{base} [{op_tag}]" if op_tag else base
    if op_tag:
        return f"op:{op_tag}"
    return f"shape:{shape_hash[:12]}"


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageDiff:
    baseline_pct: float
    current_pct: float
    delta_pct: float
    baseline_covered: int
    baseline_total: int
    current_covered: int
    current_total: int
    newly_covered: tuple[SqlBranchDelta, ...] = ()
    regressed: tuple[SqlBranchDelta, ...] = ()
    new_queries: tuple[SqlQueryCoverage, ...] = ()
    removed_queries: tuple[SqlQueryCoverage, ...] = ()
    new_unprobeable: tuple[SqlQueryCoverage, ...] = ()
    new_probe_errors: tuple[SqlQueryCoverage, ...] = ()
    root: str | None = None

    @property
    def has_regressions(self) -> bool:
        return bool(
            self.regressed or self.new_unprobeable or self.new_probe_errors or self.delta_pct < 0.0
        )

    def format_term(self, *, base_dir: Path | str | None = None) -> str:
        resolved = _resolve_base_dir(base_dir, self.root)
        lines = [
            f"SQL Coverage Diff: {self.baseline_pct:.1f}% -> {self.current_pct:.1f}% "
            f"({self.delta_pct:+.1f} pp) "
            f"[{self.baseline_covered}/{self.baseline_total} -> "
            f"{self.current_covered}/{self.current_total}]"
        ]
        _append_delta_section(lines, "Regressed branches", self.regressed, resolved)
        _append_delta_section(lines, "Newly covered branches", self.newly_covered, resolved)
        _append_query_section(lines, "New queries", self.new_queries, resolved)
        _append_query_section(lines, "Removed queries", self.removed_queries, resolved)
        _append_query_section(lines, "New unprobeable queries", self.new_unprobeable, resolved)
        _append_query_section(lines, "New probe errors", self.new_probe_errors, resolved)
        return "\n".join(lines)

    def to_json(self) -> str:
        payload = {
            "baseline_pct": self.baseline_pct,
            "current_pct": self.current_pct,
            "delta_pct": self.delta_pct,
            "baseline_covered": self.baseline_covered,
            "baseline_total": self.baseline_total,
            "current_covered": self.current_covered,
            "current_total": self.current_total,
            "has_regressions": self.has_regressions,
            "regressed": [_delta_to_dict(d) for d in self.regressed],
            "newly_covered": [_delta_to_dict(d) for d in self.newly_covered],
            "new_queries": [q.shape_hash for q in self.new_queries],
            "removed_queries": [q.shape_hash for q in self.removed_queries],
            "new_unprobeable": [q.shape_hash for q in self.new_unprobeable],
            "new_probe_errors": [q.shape_hash for q in self.new_probe_errors],
        }
        return json.dumps(payload, indent=2, sort_keys=True)


def _delta_to_dict(d: SqlBranchDelta) -> dict[str, object]:
    return {
        "shape_hash": d.shape_hash,
        "op_tag": d.op_tag,
        "branch_id": d.branch.branch_id,
        "kind": d.branch.kind.value,
        "outcome": d.branch.outcome,
        "sql_fragment": d.branch.sql_fragment,
    }


def _append_delta_section(
    lines: list[str],
    title: str,
    items: tuple[SqlBranchDelta, ...],
    base_dir: Path,
) -> None:
    if not items:
        return
    lines.append(f"\n{title} ({len(items)}):")
    for item in items:
        label = _format_query_label(item.shape_hash, item.op_tag, item.callsites, base_dir)
        b = item.branch
        lines.append(f"  {label}: {b.kind.value}:{b.outcome} — {b.sql_fragment}")


def _append_query_section(
    lines: list[str],
    title: str,
    items: tuple[SqlQueryCoverage, ...],
    base_dir: Path,
) -> None:
    if not items:
        return
    lines.append(f"\n{title} ({len(items)}):")
    for q in items:
        label = _format_query_label(q.shape_hash, q.op_tag, q.callsites, base_dir)
        lines.append(f"  {label}")


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlReportTargets:
    show_term: bool
    show_missing: bool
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
        default_term_missing: bool = True,
    ) -> SqlReportTargets:
        if not specs:
            return cls(show_term=default_term_missing, show_missing=default_term_missing)
        show_term = False
        show_missing = False
        json_list: list[Path] = []
        lcov_list: list[Path] = []
        cobertura_list: list[Path] = []
        codequality_list: list[Path] = []
        probes_list: list[Path] = []
        buckets: dict[str, list[Path]] = {
            "json": json_list,
            "lcov": lcov_list,
            "cobertura": cobertura_list,
            "codequality": codequality_list,
            "probes": probes_list,
        }
        for raw in specs:
            spec = raw.strip()
            if spec == "term":
                show_term = True
            elif spec == "term-missing":
                show_term = True
                show_missing = True
            elif ":" in spec:
                kind, path_str = spec.split(":", 1)
                if kind not in buckets:
                    raise ValueError(f"Invalid SQL coverage report spec: {raw!r}")
                cleaned = path_str.strip()
                if not cleaned:
                    raise ValueError(
                        f"SQL coverage report spec {raw!r} requires a non-empty file path."
                    )
                buckets[kind].append(Path(cleaned))
            else:
                raise ValueError(f"Invalid SQL coverage report spec: {raw!r}")
        return cls(
            show_term=show_term,
            show_missing=show_missing,
            json_paths=tuple(json_list),
            lcov_paths=tuple(lcov_list),
            cobertura_paths=tuple(cobertura_list),
            codequality_paths=tuple(codequality_list),
            probes_paths=tuple(probes_list),
        )

    def write_files(
        self,
        report: _ReportExportProto,
        *,
        base_dir: Path | None = None,
    ) -> None:
        _write_paths(self.json_paths, report.to_json)
        _write_paths(self.lcov_paths, lambda: report.to_lcov(base_dir=base_dir))
        _write_paths(self.cobertura_paths, lambda: report.to_cobertura(base_dir=base_dir))
        _write_paths(self.codequality_paths, lambda: report.to_codequality(base_dir=base_dir))
        _write_paths(self.probes_paths, lambda: report.to_probes_sql(base_dir=base_dir))


def _write_paths(paths: tuple[Path, ...], render: object) -> None:
    if not paths:
        return
    if not callable(render):  # pragma: no cover
        return
    content = str(render())
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _validate_threshold(min_pct: float) -> None:
    if isinstance(min_pct, bool) or not math.isfinite(min_pct) or not (0.0 <= min_pct <= 100.0):
        raise ValueError(f"Threshold must be between 0.0 and 100.0, got {min_pct}")


__all__ = [
    "SqlBranch",
    "SqlBranchDelta",
    "SqlCallsite",
    "SqlCoverageDiff",
    "SqlQueryCoverage",
    "SqlReportTargets",
    "_format_callsite",
    "_format_query_label",
    "_normalize_path_posix",
    "_resolve_base_dir",
    "_validate_threshold",
]
