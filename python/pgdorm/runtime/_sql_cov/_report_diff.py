"""Structured SQL coverage diffing and output target specs."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pgdorm.runtime._sql_cov._report_merge import _collect_query_branch_deltas
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranchDelta,
    SqlQueryCoverage,
    _format_delta_lines,
    _format_query_delta_lines,
    _parse_prefixed_report_path,
    _resolve_base_dir,
    _write_report_files,
)


class _ReportLike(Protocol):
    @property
    def queries(self) -> tuple[SqlQueryCoverage, ...]: ...

    @property
    def root(self) -> str | None: ...

    @property
    def total_branches(self) -> int: ...

    @property
    def covered_branches(self) -> int: ...

    @property
    def coverage_pct(self) -> float: ...

    @property
    def unacknowledged_unprobeable_queries(self) -> tuple[SqlQueryCoverage, ...]: ...

    @property
    def probe_error_queries(self) -> tuple[SqlQueryCoverage, ...]: ...

    def to_json(self, *, indent: int = 2) -> str: ...

    def to_lcov(self, *, base_dir: Path | str | None = None) -> str: ...

    def to_cobertura(self, *, base_dir: Path | str | None = None, timestamp: int = 0) -> str: ...

    def to_codequality(self, *, base_dir: Path | str | None = None, indent: int = 2) -> str: ...

    def to_probes_sql(self, *, base_dir: Path | str | None = None) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageDiff:
    """Structured diff comparing a current `SqlCoverageReport` against a baseline."""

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
        sign = "+" if self.delta_pct >= 0.0 else ""
        lines: list[str] = [
            f"SQL Coverage Diff: {self.baseline_pct:.1f}% -> {self.current_pct:.1f}% "
            f"({sign}{self.delta_pct:.1f} pp) "
            f"[{self.baseline_covered}/{self.baseline_total} -> "
            f"{self.current_covered}/{self.current_total} branches]"
        ]
        lines.extend(_format_delta_lines("Regressed branches", "REGRESS", self.regressed, resolved))
        lines.extend(
            _format_delta_lines("Newly covered branches", "COVERED", self.newly_covered, resolved)
        )
        lines.extend(_format_query_delta_lines("New queries", "NEW", self.new_queries, resolved))
        lines.extend(
            _format_query_delta_lines("Removed queries", "REMOVED", self.removed_queries, resolved)
        )
        lines.extend(
            _format_query_delta_lines(
                "New unprobeable queries", "UNPROBEABLE", self.new_unprobeable, resolved
            )
        )
        lines.extend(
            _format_query_delta_lines(
                "New probe errors", "PROBE_ERR", self.new_probe_errors, resolved
            )
        )
        return "\n".join(lines)

    def to_payload(self) -> dict[str, object]:
        return {
            "baseline_pct": self.baseline_pct,
            "current_pct": self.current_pct,
            "delta_pct": self.delta_pct,
            "baseline_covered": self.baseline_covered,
            "baseline_total": self.baseline_total,
            "current_covered": self.current_covered,
            "current_total": self.current_total,
            "has_regressions": self.has_regressions,
            "newly_covered": [d.to_payload() for d in self.newly_covered],
            "regressed": [d.to_payload() for d in self.regressed],
            "new_queries": [q.shape_hash for q in self.new_queries],
            "removed_queries": [q.shape_hash for q in self.removed_queries],
            "new_unprobeable": [q.shape_hash for q in self.new_unprobeable],
            "new_probe_errors": [q.shape_hash for q in self.new_probe_errors],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_payload(), indent=indent)


def _diff_reports(
    *,
    current: _ReportLike,
    baseline: _ReportLike,
) -> SqlCoverageDiff:
    base_by_hash = {q.shape_hash: q for q in baseline.queries}
    curr_by_hash = {q.shape_hash: q for q in current.queries}
    newly_covered: list[SqlBranchDelta] = []
    regressed: list[SqlBranchDelta] = []
    new_queries: list[SqlQueryCoverage] = []
    for q in current.queries:
        prev = base_by_hash.get(q.shape_hash)
        if prev is None:
            new_queries.append(q)
        else:
            _collect_query_branch_deltas(q, prev, newly_covered, regressed)
    removed_queries = tuple(q for q in baseline.queries if q.shape_hash not in curr_by_hash)
    base_unprobeable = {q.shape_hash for q in baseline.unacknowledged_unprobeable_queries}
    new_unprobeable = tuple(
        q
        for q in current.unacknowledged_unprobeable_queries
        if q.shape_hash not in base_unprobeable
    )
    base_probe_errs = {q.shape_hash for q in baseline.probe_error_queries}
    new_probe_errors = tuple(
        q for q in current.probe_error_queries if q.shape_hash not in base_probe_errs
    )
    raw_delta = round(current.coverage_pct - baseline.coverage_pct, 6)
    delta_pct = 0.0 if raw_delta == 0.0 else raw_delta
    return SqlCoverageDiff(
        baseline_pct=baseline.coverage_pct,
        current_pct=current.coverage_pct,
        delta_pct=delta_pct,
        baseline_covered=baseline.covered_branches,
        baseline_total=baseline.total_branches,
        current_covered=current.covered_branches,
        current_total=current.total_branches,
        newly_covered=tuple(newly_covered),
        regressed=tuple(regressed),
        new_queries=tuple(new_queries),
        removed_queries=removed_queries,
        new_unprobeable=new_unprobeable,
        new_probe_errors=new_probe_errors,
        root=current.root or baseline.root,
    )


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

    def write_files(self, report: _ReportLike, *, base_dir: Path | None = None) -> None:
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
