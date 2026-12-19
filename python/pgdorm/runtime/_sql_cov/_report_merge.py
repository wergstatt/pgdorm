from collections.abc import Iterable, Mapping
from dataclasses import replace

from pgdorm.enums import SqlBranchKind
from pgdorm.runtime._sql_cov._export_formats import _query_sort_key
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlBranchDelta,
    SqlCallsite,
    SqlQueryCoverage,
)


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
