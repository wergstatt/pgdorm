"""Payload JSON schema validation and serialization for SQL AST branch coverage."""

from collections.abc import Mapping
from pathlib import Path

from pgdorm.enums import SqlBranchKind
from pgdorm.model import JsonValue
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
    merge_query_sequences,
)

SCHEMA_VERSION = 1


def _require_str(mapping: Mapping[str, object], key: str) -> str:
    val = mapping.get(key)
    if not isinstance(val, str):
        raise TypeError(f"Expected string for '{key}'.")
    return val


def _optional_str(
    mapping: Mapping[str, object], key: str, *, reject_blank: bool = False
) -> str | None:
    val = mapping.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise TypeError(f"Expected str | None for '{key}'.")
    if reject_blank:
        stripped = val.strip()
        if not stripped:
            raise ValueError(f"'{key}' must be a non-empty string when present.")
        return stripped
    return val


def _require_nonneg_int(
    mapping: Mapping[str, object], key: str, *, default: int | None = None
) -> int:
    val = mapping.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Expected int for '{key}'.")
    if val < 0:
        raise ValueError(f"{key} must be non-negative, got {val}.")
    return val


def _parse_callsites(raw: object) -> tuple[SqlCallsite, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError("Expected list for 'callsites'.")
    out: list[SqlCallsite] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise TypeError("Expected object inside 'callsites'.")
        is_def = item.get("is_definition", False)
        if not isinstance(is_def, bool):
            raise TypeError("Expected bool for 'is_definition'.")
        out.append(
            SqlCallsite(
                file=Path(_require_str(item, "file")),
                line=_require_nonneg_int(item, "line"),
                function=_require_str(item, "function"),
                is_definition=is_def,
            )
        )
    return tuple(out)


def _parse_branches(raw: object) -> tuple[SqlBranch, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError("Expected list for 'branches'.")
    out: list[SqlBranch] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise TypeError("Expected object inside 'branches'.")
        kind_raw = _require_str(item, "kind")
        out.append(
            SqlBranch(
                branch_id=_require_str(item, "branch_id"),
                kind=SqlBranchKind(kind_raw),
                outcome=_require_str(item, "outcome"),
                sql_fragment=_require_str(item, "sql_fragment"),
                description=_require_str(item, "description"),
                decision_id=_require_nonneg_int(item, "decision_id", default=0),
            )
        )
    return tuple(out)


def _parse_hit_counts(raw: object, branch_count: int) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError("Expected list[int] for 'hit_counts'.")
    counts: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise TypeError("Expected int inside 'hit_counts'.")
        if item < 0:
            raise ValueError(f"hit_counts entries must be non-negative, got {item}.")
        counts.append(item)
    if counts and len(counts) != branch_count:
        raise ValueError(
            f"hit_counts length ({len(counts)}) does not match branches ({branch_count})."
        )
    return tuple(counts)


def _parse_str_list(raw: object, key: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise TypeError(f"Expected list[str] for '{key}'.")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError(f"Expected str inside '{key}'.")
        out.append(item)
    return tuple(out)


def _parse_query_entry(entry: object) -> SqlQueryCoverage:
    if not isinstance(entry, Mapping):
        raise TypeError("Expected object inside 'queries'.")
    mask_hex = _require_str(entry, "hit_mask_hex")
    hit_mask = int(mask_hex, 16)
    if hit_mask < 0:
        raise ValueError(f"hit_mask_hex must be non-negative, got {mask_hex!r}.")
    branches = _parse_branches(entry.get("branches"))
    raw_params = entry.get("param_names")
    param_names = None if raw_params is None else _parse_str_list(raw_params, "param_names")
    return SqlQueryCoverage(
        shape_hash=_require_str(entry, "shape_hash"),
        sql=_require_str(entry, "sql"),
        op_tag=_optional_str(entry, "op_tag"),
        callsites=_parse_callsites(entry.get("callsites")),
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=_parse_hit_counts(entry.get("hit_counts"), len(branches)),
        executions=_require_nonneg_int(entry, "executions"),
        unprobeable_reason=_optional_str(entry, "unprobeable_reason", reject_blank=True),
        unprobeable_ack_reason=_optional_str(entry, "unprobeable_ack_reason", reject_blank=True),
        probe_errors=_parse_str_list(entry.get("probe_errors"), "probe_errors"),
        probe_notes=_parse_str_list(entry.get("probe_notes"), "probe_notes"),
        probe_sql=_optional_str(entry, "probe_sql"),
        probe_timing=_optional_str(entry, "probe_timing"),
        param_names=param_names,
    )


def parse_payload(payload: object) -> tuple[tuple[SqlQueryCoverage, ...], str | None]:
    if not isinstance(payload, Mapping):
        raise TypeError("Expected JSON object for SQL coverage payload.")
    if "schema_version" not in payload:
        raise ValueError("Missing required 'schema_version' in SQL coverage payload.")
    ver = payload.get("schema_version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver != SCHEMA_VERSION:
        raise ValueError(f"Unsupported SQL coverage schema_version: {ver!r}.")
    if "queries" not in payload:
        raise ValueError("Missing required 'queries' in SQL coverage payload.")
    raw_queries = payload.get("queries")
    if not isinstance(raw_queries, list):
        raise TypeError("Expected list for 'queries'.")
    root = _optional_str(payload, "root")
    parsed = [_parse_query_entry(item) for item in raw_queries]
    merged = merge_query_sequences((parsed,), root=root)
    return merged, root


def _query_to_dict(q: SqlQueryCoverage) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {
        "shape_hash": q.shape_hash,
        "sql": q.sql,
        "op_tag": q.op_tag,
        "callsites": [
            {
                "file": str(cs.file),
                "line": cs.line,
                "function": cs.function,
                "is_definition": cs.is_definition,
            }
            for cs in q.callsites
        ],
        "branches": [
            {
                "branch_id": b.branch_id,
                "kind": b.kind.value,
                "outcome": b.outcome,
                "sql_fragment": b.sql_fragment,
                "description": b.description,
                "decision_id": b.decision_id,
            }
            for b in q.branches
        ],
        "hit_mask_hex": format(q.hit_mask, "x"),
        "hit_counts": list(q.hit_counts),
        "executions": q.executions,
        "unprobeable_reason": q.unprobeable_reason,
        "unprobeable_ack_reason": q.unprobeable_ack_reason,
        "probe_errors": list(q.probe_errors),
    }
    extras: dict[str, JsonValue] = {}
    if q.probe_notes:
        extras.update(probe_notes=list(q.probe_notes))
    if q.probe_sql is not None:
        extras.update(probe_sql=q.probe_sql)
    if q.probe_timing is not None:
        extras.update(probe_timing=q.probe_timing)
    if q.param_names is not None:
        extras.update(param_names=list(q.param_names))
    if extras:
        out.update(extras)
    return out


def build_payload(queries: tuple[SqlQueryCoverage, ...], root: str | None) -> dict[str, JsonValue]:
    total = sum(q.total_count for q in queries)
    covered = sum(q.covered_count for q in queries)
    pct = 0.0 if total == 0 else (covered / total) * 100.0
    ack_unp = sum(
        1 for q in queries if q.unprobeable_reason is not None and q.unprobeable_ack_reason
    )
    unack_unp = sum(
        1 for q in queries if q.unprobeable_reason is not None and not q.unprobeable_ack_reason
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "root": root,
        "summary": {
            "total_branches": total,
            "covered_branches": covered,
            "coverage_pct": pct,
            "queries": len(queries),
            "unprobeable_queries": ack_unp + unack_unp,
            "acknowledged_unprobeable_queries": ack_unp,
            "unacknowledged_unprobeable_queries": unack_unp,
        },
        "queries": [_query_to_dict(q) for q in queries],
    }
