import json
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


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranch:
    """Static structural branch point extracted from a compiled PostgreSQL AST."""

    branch_id: str
    kind: SqlBranchKind
    outcome: str
    sql_fragment: str
    description: str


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
    probe_errors: tuple[str, ...] = ()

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
        op_tag=left.op_tag or right.op_tag,
        callsites=tuple(dict.fromkeys((*left.callsites, *right.callsites))),
        branches=branches,
        hit_mask=left.hit_mask | right.hit_mask,
        hit_counts=_merge_hit_counts(left.hit_counts, right.hit_counts, len(branches)),
        executions=left.executions + right.executions,
        unprobeable_reason=left.unprobeable_reason,
        probe_errors=tuple(dict.fromkeys((*left.probe_errors, *right.probe_errors))),
    )


def _merge_queries(queries: Iterable[SqlQueryCoverage]) -> tuple[SqlQueryCoverage, ...]:
    by_hash: dict[str, SqlQueryCoverage] = {}
    for q in queries:
        existing = by_hash.get(q.shape_hash)
        by_hash[q.shape_hash] = q if existing is None else _merge_query(existing, q)
    return tuple(sorted(by_hash.values(), key=_query_sort_key))


def _short_path(file_path: str) -> str:
    try:
        return Path(file_path).resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return file_path


def _query_label(q: SqlQueryCoverage) -> str:
    if q.callsites:
        cs = q.callsites[0]
        loc = f"{_short_path(cs.file)}:{cs.line} ({cs.function})"
        return f"{loc} [{q.op_tag}]" if q.op_tag else loc
    return f"[{q.op_tag}] ({q.shape_hash[:8]})" if q.op_tag else q.shape_hash[:12]


def _format_missed_lines(q: SqlQueryCoverage) -> list[str]:
    return [
        f"    MISS {b.kind.value}:{b.outcome} — {b.sql_fragment} ({b.description})"
        for b in q.missed_branches
    ]


def _format_unprobeable_section(queries: tuple[SqlQueryCoverage, ...]) -> list[str]:
    if not queries:
        return []
    lines = ["", f"Unprobeable queries ({len(queries)}):"]
    for q in queries:
        lines.append(f"  SKIP {_query_label(q)} — {q.unprobeable_reason}")
    return lines


def _format_probe_error_section(queries: tuple[SqlQueryCoverage, ...]) -> list[str]:
    if not queries:
        return []
    lines = ["", f"Probe errors ({len(queries)}):"]
    for q in queries:
        for err in q.probe_errors:
            lines.append(f"  ERROR {_query_label(q)} — {err}")
    return lines


def _callsite_to_dict(cs: SqlCallsite) -> dict[str, object]:
    return {"file": cs.file, "line": cs.line, "function": cs.function}


def _branch_to_dict(branch: SqlBranch) -> dict[str, object]:
    return {
        "branch_id": branch.branch_id,
        "kind": branch.kind.value,
        "outcome": branch.outcome,
        "sql_fragment": branch.sql_fragment,
        "description": branch.description,
    }


def _query_to_dict(q: SqlQueryCoverage) -> dict[str, object]:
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
        "probe_errors": list(q.probe_errors),
        "covered_count": q.covered_count,
        "total_count": q.total_count,
        "coverage_pct": q.coverage_pct,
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


def _require_int(mapping: Mapping[str, object], key: str) -> int:
    val = mapping.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for {key!r}, got {type(val).__name__}")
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
    )


def _parse_branch(item: Mapping[str, object]) -> SqlBranch:
    return SqlBranch(
        branch_id=_require_str(item, "branch_id"),
        kind=SqlBranchKind(_require_str(item, "kind")),
        outcome=_require_str(item, "outcome"),
        sql_fragment=_require_str(item, "sql_fragment"),
        description=_require_str(item, "description"),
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
    return SqlQueryCoverage(
        shape_hash=_require_str(item, "shape_hash"),
        sql=_require_str(item, "sql"),
        op_tag=_require_opt_str(item, "op_tag"),
        callsites=tuple(_parse_callsite(cs) for cs in _require_mapping_list(item, "callsites")),
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=executions,
        unprobeable_reason=_require_opt_str(item, "unprobeable_reason"),
        probe_errors=_require_str_tuple(item, "probe_errors"),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageReport:
    """Immutable structural SQL branch coverage report across executed queries."""

    queries: tuple[SqlQueryCoverage, ...] = ()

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
    def probe_error_queries(self) -> tuple[SqlQueryCoverage, ...]:
        return tuple(q for q in self.queries if q.probe_errors)

    def merge(self, other: SqlCoverageReport) -> SqlCoverageReport:
        return SqlCoverageReport(queries=_merge_queries((*self.queries, *other.queries)))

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

    def format_term(self, *, show_missing: bool = True) -> str:
        lines: list[str] = ["pgdorm SQL Branch Coverage"]
        branchless = 0
        for q in self.queries:
            if q.unprobeable_reason is not None:
                continue
            if q.total_count == 0:
                branchless += 1
                continue
            lines.append(
                f"  {_query_label(q)}: {q.covered_count}/{q.total_count} "
                f"({q.coverage_pct:.1f}%) [{q.executions} execs]"
            )
            if show_missing and q.missed_branches:
                lines.extend(_format_missed_lines(q))
        unprobeable = self.unprobeable_queries
        probe_errs = self.probe_error_queries
        lines.extend(_format_unprobeable_section(unprobeable))
        lines.extend(_format_probe_error_section(probe_errs))
        lines.append(
            f"TOTAL: {self.covered_branches}/{self.total_branches} branches "
            f"({self.coverage_pct:.1f}%) across {len(self.queries)} queries "
            f"({branchless} branchless, {len(unprobeable)} unprobeable, "
            f"{len(probe_errs)} probe errors)"
        )
        return "\n".join(lines)

    def to_payload(self) -> dict[str, object]:
        unprobeable = self.unprobeable_queries
        probe_errs = self.probe_error_queries
        branchless = sum(
            1 for q in self.queries if q.unprobeable_reason is None and q.total_count == 0
        )
        return {
            "schema_version": _SCHEMA_VERSION,
            "summary": {
                "total_branches": self.total_branches,
                "covered_branches": self.covered_branches,
                "missed_branches": self.missed_branches,
                "coverage_pct": self.coverage_pct,
                "total_queries": len(self.queries),
                "branchless_queries": branchless,
                "unprobeable_queries": len(unprobeable),
                "probe_error_queries": len(probe_errs),
            },
            "queries": [_query_to_dict(q) for q in self.queries],
            "unprobeable_queries": [
                {
                    "shape_hash": q.shape_hash,
                    "op_tag": q.op_tag,
                    "reason": q.unprobeable_reason,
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
        if "schema_version" in payload:
            version = payload.get("schema_version")
            if isinstance(version, bool) or version != _SCHEMA_VERSION:
                raise ValueError(
                    f"Unsupported SqlCoverageReport schema_version: {version!r} "
                    f"(expected {_SCHEMA_VERSION})"
                )
        if "queries" not in payload:
            raise ValueError("Missing required 'queries' key in SqlCoverageReport payload")
        parsed = (_parse_query(item) for item in _require_mapping_list(payload, "queries"))
        return cls(queries=_merge_queries(parsed))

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
            merged = merged.merge(cls.from_json(Path(p).read_text(encoding="utf-8")))
        return merged
