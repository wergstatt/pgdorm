"""Pure architectural health check routines and finding DTOs for `pgdorm.codegraph`."""

import re
from dataclasses import dataclass

from pgdorm.codegraph._query._types import (
    SymbolMatch,
    file_priority_rank,
    is_migration_path,
    is_test_path,
)
from pgdorm.codegraph._schema import EdgeKindType, NodeKindType

_SAFE_WRITE_CONTEXTS: frozenset[str] = frozenset({"transaction", "pipeline", "builder"})
_SYSTEM_TABLE_SCHEMAS: frozenset[str] = frozenset({"pg_temp", "pg_catalog", "information_schema"})
_RUNTIME_MIGRATION_CALLS: frozenset[str] = frozenset({"diff_snapshots", "snapshot_from_tables"})
_MIGRATION_REF_EDGES: frozenset[str] = frozenset(
    {
        EdgeKindType.IMPORTS.name,
        EdgeKindType.REFERENCES.name,
        EdgeKindType.CALLS.name,
        EdgeKindType.READS_TABLE.name,
        EdgeKindType.WRITES_TABLE.name,
    }
)
_CAMEL_RE_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_RE_2 = re.compile(r"([a-z0-9])([A-Z])")


@dataclass(frozen=True, kw_only=True, slots=True)
class EdgeView:
    """Hydrated effective edge row for schema inspection, audit, and visualization."""

    file_path: str
    source_key: str
    target_key: str
    edge_kind: str
    line: int
    confidence: int
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class UntransactedWriteFinding:
    """Function or endpoint performing 2+ table writes outside a transaction or pipeline."""

    source: SymbolMatch
    target_table: str
    line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class EscapeHatchFinding:
    """Recorded Rung-2 escape hatch usage across the workspace."""

    source_name: str
    file_path: str
    line: int
    hatch_target: str
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DuplicateTableFinding:
    """Two or more non-test `PG_TABLE` symbols declaring the same `(schema, table_name)`."""

    schema_name: str
    table_name: str
    symbols: tuple[SymbolMatch, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationGuardrailFinding:
    """Migration module referencing live app models/registries or computing runtime diffs."""

    file_path: str
    line: int
    kind: str
    target: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class AuditReport:
    """Architectural health findings across the effective workspace codegraph."""

    repo_key: str
    workspace: str
    indexed: bool
    untransacted_writes: tuple[UntransactedWriteFinding, ...]
    escape_hatches: tuple[EscapeHatchFinding, ...]
    unreferenced_columns: tuple[SymbolMatch, ...]
    uncovered_sql_shapes: tuple[SymbolMatch, ...]
    top_hotspots: tuple[SymbolMatch, ...]
    duplicate_tables: tuple[DuplicateTableFinding, ...] = ()
    live_models_in_migrations: tuple[MigrationGuardrailFinding, ...] = ()


def _camel_to_snake(name: str) -> str:
    return _CAMEL_RE_2.sub(r"\1_\2", _CAMEL_RE_1.sub(r"\1_\2", name)).lower()


def _group_untransacted_write_edges(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> dict[str, list[EdgeView]]:
    by_src: dict[str, list[EdgeView]] = {}
    for edge in edges:
        if edge.edge_kind != EdgeKindType.WRITES_TABLE.name:
            continue
        if edge.detail in _SAFE_WRITE_CONTEXTS:
            continue
        src = node_map.get(edge.source_key)
        if src is None or src.kind == NodeKindType.SQL_SHAPE.name or is_test_path(src.file_path):
            continue
        by_src.setdefault(src.symbol_key, []).append(edge)
    return by_src


def _untransacted_write_unit_count(write_edges: list[EdgeView]) -> int:
    cte_groups: set[str] = set()
    standalone = 0
    for edge in write_edges:
        if edge.detail.startswith("cte:"):
            cte_groups.add(edge.detail)
        else:
            standalone += 1
    return standalone + len(cte_groups)


def find_untransacted_writes(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[UntransactedWriteFinding, ...]:
    """Flag non-test callables performing 2+ table writes outside a transaction or pipeline."""
    findings: list[UntransactedWriteFinding] = []
    for src_key, write_edges in _group_untransacted_write_edges(node_map, edges).items():
        if _untransacted_write_unit_count(write_edges) < 2:
            continue
        src = node_map[src_key]
        seen_targets: set[str] = set()
        for edge in sorted(write_edges, key=lambda e: (e.line, e.target_key)):
            if edge.target_key in seen_targets:
                continue
            seen_targets.add(edge.target_key)
            tgt = node_map.get(edge.target_key)
            findings.append(
                UntransactedWriteFinding(
                    source=src,
                    target_table=tgt.qualified_name if tgt else edge.target_key,
                    line=edge.line,
                )
            )
    findings.sort(
        key=lambda f: (
            file_priority_rank(f.source.file_path),
            f.source.file_path,
            f.line,
            f.target_table,
        )
    )
    return tuple(findings)


def find_escape_hatches(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[EscapeHatchFinding, ...]:
    findings: list[EscapeHatchFinding] = []
    for edge in edges:
        if edge.edge_kind != EdgeKindType.USES_ESCAPE_HATCH.name:
            continue
        src = node_map.get(edge.source_key)
        findings.append(
            EscapeHatchFinding(
                source_name=src.qualified_name if src else edge.source_key,
                file_path=edge.file_path,
                line=edge.line,
                hatch_target=edge.target_key,
                reason=edge.detail,
            )
        )
    findings.sort(key=lambda f: (f.file_path, f.line, f.hatch_target))
    return tuple(findings)


def find_unreferenced_columns(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[SymbolMatch, ...]:
    used_cols = {
        e.target_key
        for e in edges
        if e.edge_kind in (EdgeKindType.READS_COLUMN.name, EdgeKindType.WRITES_COLUMN.name)
    }
    unused = [
        sym
        for sym in node_map.values()
        if sym.kind == NodeKindType.PG_COLUMN.name
        and not sym.metadata.is_pk
        and not is_test_path(sym.file_path)
        and sym.symbol_key not in used_cols
    ]
    unused.sort(key=lambda s: (s.file_path, s.start_line, s.name))
    return tuple(unused)


def find_duplicate_tables(
    node_map: dict[str, SymbolMatch],
) -> tuple[DuplicateTableFinding, ...]:
    """Warn when 2+ non-test permanent `PG_TABLE` symbols declare the same `(schema, table)`."""
    by_target: dict[tuple[str, str], list[SymbolMatch]] = {}
    for sym in node_map.values():
        if sym.kind != NodeKindType.PG_TABLE.name or is_test_path(sym.file_path):
            continue
        if sym.metadata.schema_name in _SYSTEM_TABLE_SCHEMAS:
            continue
        schema_name = sym.metadata.schema_name or "public"
        table_name = _camel_to_snake(sym.name)
        by_target.setdefault((schema_name, table_name), []).append(sym)
    findings: list[DuplicateTableFinding] = []
    for (schema_name, table_name), group in sorted(by_target.items()):
        if len(group) < 2:
            continue
        group.sort(key=lambda s: (s.file_path, s.start_line, s.qualified_name))
        findings.append(
            DuplicateTableFinding(
                schema_name=schema_name,
                table_name=table_name,
                symbols=tuple(group),
            )
        )
    return tuple(findings)


def _classify_migration_edge(
    edge: EdgeView,
    live_tables: dict[str, SymbolMatch],
    live_registries: set[str],
) -> tuple[tuple[str, str, str], MigrationGuardrailFinding] | None:
    if edge.edge_kind == EdgeKindType.CALLS.name:
        leaf = edge.target_key.removeprefix("py:").rsplit(".", maxsplit=1)[-1]
        if leaf in _RUNTIME_MIGRATION_CALLS:
            return (
                (edge.file_path, "runtime_snapshot_call", leaf),
                MigrationGuardrailFinding(
                    file_path=edge.file_path,
                    line=edge.line,
                    kind="runtime_snapshot_call",
                    target=leaf,
                    detail=f"runtime {leaf}() call in migration; render static ops instead",
                ),
            )
    if edge.edge_kind not in _MIGRATION_REF_EDGES:
        return None
    if (tbl := live_tables.get(edge.target_key)) is not None:
        return (
            (edge.file_path, "live_model_import", tbl.symbol_key),
            MigrationGuardrailFinding(
                file_path=edge.file_path,
                line=edge.line,
                kind="live_model_import",
                target=tbl.qualified_name,
                detail=f"references live PG_TABLE from {tbl.file_path}",
            ),
        )
    if edge.target_key in live_registries:
        reg_name = edge.target_key.removeprefix("py:")
        return (
            (edge.file_path, "live_registry_import", edge.target_key),
            MigrationGuardrailFinding(
                file_path=edge.file_path,
                line=edge.line,
                kind="live_registry_import",
                target=reg_name,
                detail="references live pg.Registry in migration",
            ),
        )
    return None


def find_live_models_in_migrations(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[MigrationGuardrailFinding, ...]:
    """Warn when `migrations/` modules import live app tables/registries or diff at runtime."""
    live_tables = {
        s.symbol_key: s
        for s in node_map.values()
        if s.kind == NodeKindType.PG_TABLE.name
        and not is_test_path(s.file_path)
        and not is_migration_path(s.file_path)
    }
    live_registries = {
        e.target_key
        for e in edges
        if e.edge_kind == EdgeKindType.REGISTERS_IN.name
        and not is_test_path(e.file_path)
        and not is_migration_path(e.file_path)
    }
    findings: list[MigrationGuardrailFinding] = []
    seen: set[tuple[str, str, str]] = set()
    mig_edges = sorted(
        (e for e in edges if is_migration_path(e.file_path)),
        key=lambda e: (e.file_path, e.line, e.target_key),
    )
    for edge in mig_edges:
        classified = _classify_migration_edge(edge, live_tables, live_registries)
        if classified is None or classified[0] in seen:
            continue
        seen.add(classified[0])
        findings.append(classified[1])
    return tuple(findings)


def find_top_hotspots(
    node_map: dict[str, SymbolMatch],
    limit: int,
) -> tuple[SymbolMatch, ...]:
    scored = [
        s
        for s in node_map.values()
        if (s.hotspot_score is not None and s.hotspot_score > 0)
        or (s.cognitive_complexity is not None and s.cognitive_complexity > 0)
    ]
    scored.sort(
        key=lambda s: (
            -(s.hotspot_score or 0),
            -(s.cognitive_complexity or 0),
            s.file_path,
            s.start_line,
        )
    )
    return tuple(scored[: max(0, limit)])
