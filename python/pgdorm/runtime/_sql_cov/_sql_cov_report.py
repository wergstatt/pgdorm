"""Immutable `SqlCoverageReport` facade for merging, diffing, asserting, and exporting."""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.model import JsonValue
from pgdorm.runtime._sql_cov._export_formats import (
    render_cobertura,
    render_codequality,
    render_lcov,
    render_probes_sql,
    render_query_manifest,
    render_term,
)
from pgdorm.runtime._sql_cov._payload_codec import (
    build_payload,
    parse_payload,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranchDelta,
    SqlCoverageDiff,
    SqlQueryCoverage,
    _validate_threshold,
    merge_query_sequences,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageReport:
    queries: tuple[SqlQueryCoverage, ...] = ()
    root: str | None = None

    @property
    def total_branches(self) -> int:
        return sum(q.total_count for q in self.queries)

    @property
    def covered_branches(self) -> int:
        return sum(q.covered_count for q in self.queries)

    @property
    def missed_branches(self) -> int:
        return self.total_branches - self.covered_branches

    @property
    def coverage_pct(self) -> float:
        total = self.total_branches
        return 100.0 if total == 0 else (self.covered_branches / total) * 100.0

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

    def merge(self, *others: SqlCoverageReport) -> SqlCoverageReport:
        all_reports = (self, *others)
        roots = [r.root for r in all_reports if r.root is not None]
        merged_root = min(roots) if roots else None
        merged = merge_query_sequences((r.queries for r in all_reports), root=merged_root)
        return SqlCoverageReport(queries=merged, root=merged_root)

    def diff(self, baseline: SqlCoverageReport) -> SqlCoverageDiff:
        base_map = {q.shape_hash: q for q in baseline.queries}
        curr_map = {q.shape_hash: q for q in self.queries}
        newly_covered: list[SqlBranchDelta] = []
        regressed: list[SqlBranchDelta] = []
        new_queries: list[SqlQueryCoverage] = []
        new_unprobeable: list[SqlQueryCoverage] = []
        new_probe_errors: list[SqlQueryCoverage] = []

        for h in sorted(curr_map):
            curr = curr_map[h]
            base = base_map.get(h)
            _classify_diff_query(
                base, curr, new_queries, new_unprobeable, new_probe_errors, newly_covered, regressed
            )

        removed_queries = tuple(base_map[h] for h in sorted(base_map) if h not in curr_map)
        return SqlCoverageDiff(
            baseline_pct=baseline.coverage_pct,
            current_pct=self.coverage_pct,
            delta_pct=self.coverage_pct - baseline.coverage_pct,
            baseline_covered=baseline.covered_branches,
            baseline_total=baseline.total_branches,
            current_covered=self.covered_branches,
            current_total=self.total_branches,
            newly_covered=tuple(newly_covered),
            regressed=tuple(regressed),
            new_queries=tuple(new_queries),
            removed_queries=removed_queries,
            new_unprobeable=tuple(new_unprobeable),
            new_probe_errors=tuple(new_probe_errors),
            root=self.root or baseline.root,
        )

    def assert_min_coverage(
        self,
        min_pct: float,
        *,
        allow_unprobeable: bool = False,
        allow_probe_errors: bool = False,
    ) -> None:
        _validate_threshold(min_pct)
        if not allow_probe_errors and self.probe_error_queries:
            raise AssertionError(
                f"SQL coverage observed {len(self.probe_error_queries)} query(ies) with "
                f"probe errors:\n{self.format_term()}"
            )
        if not allow_unprobeable and self.unacknowledged_unprobeable_queries:
            raise AssertionError(
                f"SQL coverage observed {len(self.unacknowledged_unprobeable_queries)} "
                f"unacknowledged unprobeable query(ies):\n{self.format_term()}"
            )
        if min_pct > 0.0 and self.total_branches == 0:
            raise AssertionError(
                f"Required SQL branch coverage >= {min_pct:.1f}%, but 0/0 coverable branches "
                "were observed."
            )
        if self.total_branches > 0 and self.coverage_pct < min_pct:
            raise AssertionError(
                f"SQL branch coverage {self.coverage_pct:.1f}% "
                f"({self.covered_branches}/{self.total_branches}) "
                f"is below minimum {min_pct:.1f}%:\n{self.format_term()}"
            )

    def format_term(
        self,
        *,
        show_missing: bool = True,
        base_dir: Path | str | None = None,
    ) -> str:
        return render_term(
            self.queries, show_missing=show_missing, base_dir=base_dir, root=self.root
        )

    def to_payload(self) -> dict[str, JsonValue]:
        return build_payload(self.queries, self.root)

    def to_json(self) -> str:
        return json.dumps(self.to_payload(), indent=2, sort_keys=True)

    @classmethod
    def from_payload(cls, payload: Mapping[str, JsonValue]) -> SqlCoverageReport:
        queries, root = parse_payload(payload)
        return cls(queries=queries, root=root)

    @classmethod
    def from_json(cls, text: str) -> SqlCoverageReport:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid SQL coverage JSON: {exc}") from exc
        return cls.from_payload(data)

    @classmethod
    def merge_json_files(
        cls, paths: Sequence[Path | str] | Iterable[Path | str]
    ) -> SqlCoverageReport:
        reports: list[SqlCoverageReport] = []
        for raw_path in paths:
            p = Path(raw_path)
            try:
                text = p.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError(f"Failed to read SQL coverage shard {p}: {exc}") from exc
            try:
                reports.append(cls.from_json(text))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid SQL coverage shard {p}: {exc}") from exc
        if not reports:
            return cls()
        return reports[0].merge(*reports[1:])

    def to_lcov(self, *, base_dir: Path | str | None = None) -> str:
        return render_lcov(self.queries, base_dir=base_dir, root=self.root)

    def to_cobertura(
        self,
        *,
        base_dir: Path | str | None = None,
        timestamp: int | None = None,
    ) -> str:
        return render_cobertura(
            self.queries, base_dir=base_dir, root=self.root, timestamp=timestamp
        )

    def to_codequality(self, *, base_dir: Path | str | None = None) -> str:
        return render_codequality(self.queries, base_dir=base_dir, root=self.root)

    def to_probes_sql(self, *, base_dir: Path | str | None = None) -> str:
        return render_probes_sql(self.queries, base_dir=base_dir, root=self.root)

    def to_manifest(self, *, base_dir: Path | str | None = None) -> str:
        return render_query_manifest(self.queries, base_dir=base_dir, root=self.root)


def _is_unack_unprobeable(q: SqlQueryCoverage) -> bool:
    return q.unprobeable_reason is not None and q.unprobeable_ack_reason is None


def _classify_diff_query(
    base: SqlQueryCoverage | None,
    curr: SqlQueryCoverage,
    new_queries: list[SqlQueryCoverage],
    new_unprobeable: list[SqlQueryCoverage],
    new_probe_errors: list[SqlQueryCoverage],
    newly_covered: list[SqlBranchDelta],
    regressed: list[SqlBranchDelta],
) -> None:
    if base is None:
        new_queries.append(curr)
        new_unprobeable.extend([curr] if _is_unack_unprobeable(curr) else ())
        new_probe_errors.extend([curr] if curr.probe_errors else ())
        return
    new_unprobeable.extend(
        [curr] if base.unprobeable_reason is None and _is_unack_unprobeable(curr) else ()
    )
    new_probe_errors.extend([curr] if not base.probe_errors and curr.probe_errors else ())
    _collect_branch_deltas(base, curr, newly_covered, regressed)


def _collect_branch_deltas(
    base: SqlQueryCoverage,
    curr: SqlQueryCoverage,
    newly_covered: list[SqlBranchDelta],
    regressed: list[SqlBranchDelta],
) -> None:
    base_hits = {b.branch_id: bool((base.hit_mask >> i) & 1) for i, b in enumerate(base.branches)}
    callsites = curr.callsites or base.callsites
    for i, b in enumerate(curr.branches):
        was_hit = base_hits.get(b.branch_id)
        is_hit = bool((curr.hit_mask >> i) & 1)
        if was_hit is not None and was_hit != is_hit:
            delta = SqlBranchDelta(
                shape_hash=curr.shape_hash,
                sql=curr.sql,
                op_tag=curr.op_tag or base.op_tag,
                callsites=callsites,
                branch=b,
            )
            (regressed if was_hit else newly_covered).append(delta)


__all__ = ["SqlCoverageReport"]
