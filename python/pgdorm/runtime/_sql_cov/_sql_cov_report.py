import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.runtime._sql_cov._report_diff import (
    SqlCoverageDiff,
    _diff_reports,
)
from pgdorm.runtime._sql_cov._report_merge import (
    _merge_opt_str,
    _merge_queries,
    _parse_query,
    _require_mapping_list,
    _require_opt_str,
)
from pgdorm.runtime._sql_cov._report_model import (
    _SCHEMA_VERSION,
    SqlQueryCoverage,
    _callsite_to_dict,
    _format_missed_lines,
    _format_probe_error_section,
    _format_stale_ack_section,
    _format_unprobeable_section,
    _query_label,
    _query_to_dict,
    _resolve_base_dir,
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
