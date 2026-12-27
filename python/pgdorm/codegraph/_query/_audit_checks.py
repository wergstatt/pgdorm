"""Pure-Python architectural guardrail checks for CodeGraph audit."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._models import (
    DuplicateTableFinding,
    LiveModelInMigrationFinding,
    SymbolMatch,
    UntransactedWriteFinding,
    file_priority_rank,
    is_migration_path,
    is_test_path,
)

_SYSTEM_SCHEMAS: frozenset[str] = frozenset({"pg_temp", "pg_catalog", "information_schema"})
_RUNTIME_SNAPSHOT_CALLS: frozenset[str] = frozenset({"diff_snapshots", "snapshot_from_tables"})
_SAFE_WRITE_DETAILS: frozenset[str] = frozenset(
    {"transaction", "pipeline", "builder", "migration_op"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class EdgeView:
    file_path: str
    source_key: str
    target_key: str
    edge_kind: str
    line: int
    confidence: int
    detail: str


def _camel_to_snake(name: str) -> str:
    out: list[str] = []
    for idx, ch in enumerate(name):
        if (
            ch.isupper()
            and idx > 0
            and (name[idx - 1].islower() or (idx + 1 < len(name) and name[idx + 1].islower()))
        ):
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _group_unprotected_writes(
    node_map: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> dict[str, list[EdgeView]]:
    writes_by_src: dict[str, list[EdgeView]] = {}
    for edge in edges:
        if edge.edge_kind != "WRITES_TABLE" or edge.detail in _SAFE_WRITE_DETAILS:
            continue
        src = node_map.get(edge.source_key)
        if src is not None and src.kind != "SQL_SHAPE":
            writes_by_src.setdefault(edge.source_key, []).append(edge)
    return writes_by_src


def _findings_for_source(
    src: SymbolMatch,
    src_writes: Sequence[EdgeView],
    node_map: Mapping[str, SymbolMatch],
) -> list[UntransactedWriteFinding]:
    units = {
        edge.detail if edge.detail.startswith("cte:") else f"stmt:{idx}:{edge.line}"
        for idx, edge in enumerate(src_writes)
    }
    if len(units) < 2:
        return []
    out: list[UntransactedWriteFinding] = []
    seen_targets: set[str] = set()
    for edge in sorted(src_writes, key=lambda e: (e.line, e.target_key)):
        tgt_sym = node_map.get(edge.target_key)
        tgt_name = tgt_sym.qualified_name if tgt_sym is not None else edge.target_key
        if tgt_name not in seen_targets:
            seen_targets.add(tgt_name)
            out.append(UntransactedWriteFinding(source=src, target_table=tgt_name, line=edge.line))
    return out


def find_untransacted_writes(
    node_map: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> tuple[UntransactedWriteFinding, ...]:
    writes_by_src = _group_unprotected_writes(node_map, edges)
    findings: list[UntransactedWriteFinding] = []
    for src_key, src_writes in writes_by_src.items():
        findings.extend(_findings_for_source(node_map[src_key], src_writes, node_map))
    findings.sort(
        key=lambda f: (
            file_priority_rank(f.source.file_path),
            f.source.file_path,
            f.line,
            f.source.name,
            f.target_table,
        )
    )
    return tuple(findings)


def find_duplicate_tables(
    node_map: Mapping[str, SymbolMatch],
) -> tuple[DuplicateTableFinding, ...]:
    grouped: dict[tuple[str, str], list[SymbolMatch]] = {}
    for sym in node_map.values():
        if sym.kind != "PG_TABLE" or is_test_path(sym.file_path):
            continue
        schema_name = sym.metadata.schema_name or "public"
        if schema_name not in _SYSTEM_SCHEMAS:
            grouped.setdefault((schema_name, _camel_to_snake(sym.name)), []).append(sym)
    return tuple(
        DuplicateTableFinding(
            schema_name=schema_name,
            table_name=table_name,
            symbols=tuple(sorted(syms, key=lambda s: (s.file_path, s.start_line))),
        )
        for (schema_name, table_name), syms in sorted(grouped.items())
        if len(syms) >= 2
    )


def _classify_migration_edge(
    edge: EdgeView,
    node_map: Mapping[str, SymbolMatch],
    pg_tables: set[str],
    registries: set[str],
) -> tuple[str, str] | None:
    if edge.target_key in pg_tables:
        return "live_model_import", node_map[edge.target_key].qualified_name
    if edge.target_key in registries:
        sym = node_map.get(edge.target_key)
        return (
            "live_registry_import",
            sym.qualified_name if sym is not None else edge.target_key.removeprefix("py:"),
        )
    if edge.edge_kind == "CALLS":
        callee_last = edge.target_key.rsplit(".", maxsplit=1)[-1]
        if callee_last in _RUNTIME_SNAPSHOT_CALLS:
            return "runtime_snapshot_call", callee_last
    return None


def find_live_models_in_migrations(
    node_map: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> tuple[LiveModelInMigrationFinding, ...]:
    pg_tables = {k for k, s in node_map.items() if s.kind == "PG_TABLE"}
    registries = {e.target_key for e in edges if e.edge_kind == "REGISTERS_IN"}
    findings: list[LiveModelInMigrationFinding] = []
    seen: set[tuple[str, str, str]] = set()
    for edge in sorted(edges, key=lambda e: (e.file_path, e.line, e.target_key)):
        if (
            edge.edge_kind == "CONTAINS"
            or edge.detail == "migration_op"
            or not is_migration_path(edge.file_path)
        ):
            continue
        hit = _classify_migration_edge(edge, node_map, pg_tables, registries)
        if hit is None:
            continue
        kind, target = hit
        dedup = (edge.file_path, kind, target)
        if dedup not in seen:
            seen.add(dedup)
            findings.append(
                LiveModelInMigrationFinding(
                    file_path=edge.file_path, line=edge.line, kind=kind, target=target
                )
            )
    return tuple(findings)
