"""Commutative, fail-closed merge algebra for `SqlCoverageReport`."""

from collections.abc import Iterable
from pathlib import Path

from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
    _normalize_path_posix,
    _resolve_base_dir,
)


def _canonicalize_callsites(callsites: Iterable[SqlCallsite]) -> tuple[SqlCallsite, ...]:
    merged: dict[tuple[str, int, str], bool] = {}
    for cs in callsites:
        key = (cs.file, cs.line, cs.function)
        merged[key] = merged.get(key, False) or cs.is_definition
    ordered = sorted(
        merged.items(),
        key=lambda item: (not item[1], item[0][0], item[0][1], item[0][2]),
    )
    return tuple(
        SqlCallsite(file=k[0], line=k[1], function=k[2], is_definition=is_def)
        for k, is_def in ordered
    )


def _pick_min_str(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _merge_ack_fail_closed(a: str | None, b: str | None) -> str | None:
    if a is None or b is None:
        return None
    return min(a, b)


def _expand_counts(q: SqlQueryCoverage) -> tuple[int, ...]:
    return q.hit_counts or tuple(1 if (q.hit_mask >> i) & 1 else 0 for i in range(len(q.branches)))


def _merge_hit_counts(a: SqlQueryCoverage, b: SqlQueryCoverage) -> tuple[int, ...]:
    if not a.branches or (not a.hit_counts and not b.hit_counts):
        return ()
    return tuple(x + y for x, y in zip(_expand_counts(a), _expand_counts(b), strict=True))


def _branches_compatible(a: tuple[SqlBranch, ...], b: tuple[SqlBranch, ...]) -> bool:
    if len(a) != len(b):
        return False
    return all(
        (x.branch_id, x.kind, x.outcome, x.sql_fragment)
        == (y.branch_id, y.kind, y.outcome, y.sql_fragment)
        for x, y in zip(a, b, strict=True)
    )


def _merge_query_pair(a: SqlQueryCoverage, b: SqlQueryCoverage) -> SqlQueryCoverage:
    if (a.unprobeable_reason is None) != (b.unprobeable_reason is None):
        raise ValueError(
            f"Cannot merge probeable and unprobeable entries for shape_hash {a.shape_hash!r}."
        )
    if a.unprobeable_reason is None and not _branches_compatible(a.branches, b.branches):
        raise ValueError(
            f"Cannot merge incompatible branches for shape_hash {a.shape_hash!r}: "
            f"{len(a.branches)} vs {len(b.branches)}."
        )
    param_names = (
        min(a.param_names, b.param_names)
        if a.param_names is not None and b.param_names is not None
        else (a.param_names if a.param_names is not None else b.param_names)
    )

    return SqlQueryCoverage(
        shape_hash=a.shape_hash,
        sql=min(a.sql, b.sql),
        op_tag=_pick_min_str(a.op_tag, b.op_tag),
        callsites=_canonicalize_callsites((*a.callsites, *b.callsites)),
        branches=a.branches or b.branches,
        hit_mask=a.hit_mask | b.hit_mask,
        hit_counts=_merge_hit_counts(a, b),
        executions=a.executions + b.executions,
        unprobeable_reason=_pick_min_str(a.unprobeable_reason, b.unprobeable_reason),
        unprobeable_ack_reason=_merge_ack_fail_closed(
            a.unprobeable_ack_reason, b.unprobeable_ack_reason
        ),
        probe_errors=tuple(sorted(set(a.probe_errors) | set(b.probe_errors))),
        probe_sql=_pick_min_str(a.probe_sql, b.probe_sql),
        probe_timing=_pick_min_str(a.probe_timing, b.probe_timing),
        param_names=param_names,
    )


def _prepared_identity(
    q: SqlQueryCoverage, base_dir: Path
) -> tuple[tuple[str, int, str], tuple[str, ...]] | None:
    if q.param_names is None:
        return None
    def_cs = next((cs for cs in q.callsites if cs.is_definition), None)
    if def_cs is None:
        return None
    norm = _normalize_path_posix(def_cs.file, base_dir)
    return ((norm, def_cs.line, def_cs.function), q.param_names)


def _dedup_unexecuted_prepared(
    queries: list[SqlQueryCoverage], root: str | None
) -> tuple[SqlQueryCoverage, ...]:
    base_dir = _resolve_base_dir(None, root)
    executed_keys: set[tuple[tuple[str, int, str], tuple[str, ...]]] = set()
    for q in queries:
        if q.executions > 0:
            key = _prepared_identity(q, base_dir)
            if key is not None:
                executed_keys.add(key)
    if not executed_keys:
        return tuple(queries)
    kept: list[SqlQueryCoverage] = []
    for q in queries:
        if q.executions == 0:
            key = _prepared_identity(q, base_dir)
            if key is not None and key in executed_keys:
                continue
        kept.append(q)
    return tuple(kept)


def merge_query_sequences(
    sequences: Iterable[Iterable[SqlQueryCoverage]],
    *,
    root: str | None = None,
) -> tuple[SqlQueryCoverage, ...]:
    by_hash: dict[str, SqlQueryCoverage] = {}
    for seq in sequences:
        for q in seq:
            existing = by_hash.get(q.shape_hash)
            if existing is None:
                by_hash[q.shape_hash] = SqlQueryCoverage(
                    shape_hash=q.shape_hash,
                    sql=q.sql,
                    op_tag=q.op_tag,
                    callsites=_canonicalize_callsites(q.callsites),
                    branches=q.branches,
                    hit_mask=q.hit_mask,
                    hit_counts=q.hit_counts,
                    executions=q.executions,
                    unprobeable_reason=q.unprobeable_reason,
                    unprobeable_ack_reason=q.unprobeable_ack_reason,
                    probe_errors=tuple(sorted(set(q.probe_errors))),
                    probe_sql=q.probe_sql,
                    probe_timing=q.probe_timing,
                    param_names=q.param_names,
                )
            else:
                by_hash[q.shape_hash] = _merge_query_pair(existing, q)
    ordered = [by_hash[h] for h in sorted(by_hash)]
    return _dedup_unexecuted_prepared(ordered, root)


__all__ = [
    "_canonicalize_callsites",
    "_merge_ack_fail_closed",
    "_merge_query_pair",
    "merge_query_sequences",
]
