import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pgdorm.enums import SqlBranchKind
from pgdorm.runtime._sql_cov_export import (
    _query_sort_key,
    _rel_posix_path,
)
lazy from pgdorm.runtime._sql_cov_export import (
    render_cobertura,
    render_codequality,
    render_lcov,
    render_probes_sql,
)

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
        param_names=left.param_names if left.param_names is not None else right.param_names,
    )


def _prepared_identity_key(
    q: SqlQueryCoverage,
) -> tuple[tuple[str, int, str], tuple[str, ...]] | None:
    if q.param_names is None:
        return None
    def_cs = next((cs for cs in q.callsites if cs.is_definition), None)
    if def_cs is None:
        return None
    return ((def_cs.file, def_cs.line, def_cs.function), q.param_names)


def _merge_queries(queries: Iterable[SqlQueryCoverage]) -> tuple[SqlQueryCoverage, ...]:
    by_hash: dict[str, SqlQueryCoverage] = {}
    for q in queries:
        existing = by_hash.get(q.shape_hash)
        by_hash[q.shape_hash] = q if existing is None else _merge_query(existing, q)
    executed_prepared = {
        key
        for q in by_hash.values()
        if q.executions > 0 and (key := _prepared_identity_key(q)) is not None
    }
    filtered = [
        q
        for q in by_hash.values()
        if not (
            q.executions == 0
            and (key := _prepared_identity_key(q)) is not None
            and key in executed_prepared
        )
    ]
    return tuple(sorted(filtered, key=_query_sort_key))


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


def _require_typed[T](
    mapping: Mapping[str, object], key: str, expected: type[T], *, label: str
) -> T:
    val = mapping.get(key)
    if (expected is int and isinstance(val, bool)) or not isinstance(val, expected):
        raise TypeError(f"Expected {label} for {key!r}, got {type(val).__name__}")
    return val


def _require_opt_typed[T](
    mapping: Mapping[str, object],
    key: str,
    expected: type[T],
    *,
    label: str,
) -> T | None:
    val = mapping.get(key)
    if val is None:
        return None
    if (expected is int and isinstance(val, bool)) or not isinstance(val, expected):
        raise TypeError(f"Expected {label} for {key!r}, got {type(val).__name__}")
    return val


def _require_str(mapping: Mapping[str, object], key: str) -> str:
    return _require_typed(mapping, key, str, label="string")


def _require_opt_str(mapping: Mapping[str, object], key: str) -> str | None:
    return _require_opt_typed(mapping, key, str, label="str | None")


def _require_opt_nonempty_str(mapping: Mapping[str, object], key: str) -> str | None:
    val = _require_opt_str(mapping, key)
    if val is None:
        return None
    trimmed = val.strip()
    if not trimmed:
        raise ValueError(f"{key!r} must be a non-empty string or null")
    return trimmed


def _require_int(mapping: Mapping[str, object], key: str) -> int:
    return _require_typed(mapping, key, int, label="int")


def _require_opt_int(mapping: Mapping[str, object], key: str, *, default: int = 0) -> int:
    val = _require_opt_typed(mapping, key, int, label="int")
    return default if val is None else val


def _require_opt_bool(mapping: Mapping[str, object], key: str, *, default: bool = False) -> bool:
    val = _require_opt_typed(mapping, key, bool, label="bool")
    return default if val is None else val


def _require_tuple_of[T](
    mapping: Mapping[str, object], key: str, expected: type[T], *, elem_label: str
) -> tuple[T, ...]:
    raw = mapping.get(key, ())
    if not isinstance(raw, list | tuple):
        raise TypeError(f"Expected list[{elem_label}] for {key!r}, got {type(raw).__name__}")
    out: list[T] = []
    for item in raw:
        if (expected is int and isinstance(item, bool)) or not isinstance(item, expected):
            raise TypeError(f"Expected {elem_label} inside {key!r}, got {type(item).__name__}")
        out.append(item)
    return tuple(out)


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
    return _require_tuple_of(mapping, key, int, elem_label="int")


def _require_str_tuple(mapping: Mapping[str, object], key: str) -> tuple[str, ...]:
    return _require_tuple_of(mapping, key, str, elem_label="str")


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
        param_names=(
            _require_str_tuple(item, "param_names") if item.get("param_names") is not None else None
        ),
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


def _branch_hit_map(query: SqlQueryCoverage) -> dict[tuple[str, SqlBranchKind, str], bool]:
    return {
        (branch.branch_id, branch.kind, branch.outcome): bool((query.hit_mask >> idx) & 1)
        for idx, branch in enumerate(query.branches)
    }


def _collect_query_branch_deltas(
    current: SqlQueryCoverage,
    baseline: SqlQueryCoverage,
    newly_covered: list[SqlBranchDelta],
    regressed: list[SqlBranchDelta],
) -> None:
    base_hits = _branch_hit_map(baseline)
    for idx, branch in enumerate(current.branches):
        key = (branch.branch_id, branch.kind, branch.outcome)
        was_hit = base_hits.get(key)
        if was_hit is None:
            continue
        is_hit = bool((current.hit_mask >> idx) & 1)
        if was_hit == is_hit:
            continue
        delta = SqlBranchDelta(
            shape_hash=current.shape_hash,
            sql=current.sql,
            op_tag=current.op_tag,
            callsites=current.callsites or baseline.callsites,
            branch=branch,
        )
        (newly_covered if is_hit else regressed).append(delta)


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
