import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.runtime._sql_cov._report_merge import (
    _collect_query_branch_deltas,
    _merge_opt_str,
    _merge_queries,
    _parse_query,
    _require_mapping_list,
    _require_opt_str,
)
from pgdorm.runtime._sql_cov._report_model import (
    _SCHEMA_VERSION,
    SqlBranchDelta,
    SqlQueryCoverage,
    _callsite_to_dict,
    _format_delta_lines,
    _format_missed_lines,
    _format_probe_error_section,
    _format_query_delta_lines,
    _format_stale_ack_section,
    _format_unprobeable_section,
    _parse_prefixed_report_path,
    _query_label,
    _query_to_dict,
    _resolve_base_dir,
    _write_report_files,
)
lazy from pgdorm.runtime._sql_cov._sql_cov_export import (
    render_cobertura,
    render_codequality,
    render_lcov,
    render_probes_sql,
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

    def assert_min_coverage(
        self,
        fail_under: float = 100.0,
        *,
        allow_unprobeable: bool = False,
        allow_probe_errors: bool = False,
    ) -> None:
        if math.isnan(fail_under) or not (0.0 <= fail_under <= 100.0):
            raise ValueError(f"fail_under must be between 0.0 and 100.0, got {fail_under}")
        if not allow_probe_errors and self.probe_error_queries:
            raise AssertionError(
                f"SQL branch coverage observed {len(self.probe_error_queries)} query(ies) "
                f"with probe errors\n{self.format_term(show_missing=True)}"
            )
        if not allow_unprobeable and (unack := self.unacknowledged_unprobeable_queries):
            raise AssertionError(
                f"SQL branch coverage observed {len(unack)} unacknowledged unprobeable "
                f"query(ies)\n{self.format_term(show_missing=True)}"
            )
        if fail_under > 0.0 and self.total_branches == 0:
            raise AssertionError(
                f"SQL branch coverage has 0/0 coverable branches (required >= {fail_under:.1f}%)"
            )
        if self.coverage_pct < fail_under:
            raise AssertionError(
                f"SQL branch coverage {self.coverage_pct:.1f}% "
                f"({self.covered_branches}/{self.total_branches}) is below required "
                f"{fail_under:.1f}%\n{self.format_term(show_missing=True)}"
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
        return render_lcov(self, base_dir=_resolve_base_dir(base_dir, self.root))

    def to_cobertura(self, *, base_dir: Path | str | None = None, timestamp: int = 0) -> str:
        """Render a strict `coverage-04.dtd` Cobertura XML report."""
        return render_cobertura(
            self, base_dir=_resolve_base_dir(base_dir, self.root), timestamp=timestamp
        )

    def to_codequality(self, *, base_dir: Path | str | None = None, indent: int = 2) -> str:
        """Render a GitLab Free Code Quality JSON array for inline MR diff annotations."""
        return render_codequality(
            self, base_dir=_resolve_base_dir(base_dir, self.root), indent=indent
        )

    def to_probes_sql(self, *, base_dir: Path | str | None = None) -> str:
        """Render a deterministic, auditable SQL file listing every query and its coverage probe."""
        return render_probes_sql(self, base_dir=_resolve_base_dir(base_dir, self.root))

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

    def diff(self, baseline: SqlCoverageReport) -> SqlCoverageDiff:
        """Compare this report against `baseline`, returning branch- and query-level deltas."""
        return _diff_reports(current=self, baseline=baseline)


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
    current: SqlCoverageReport,
    baseline: SqlCoverageReport,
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
