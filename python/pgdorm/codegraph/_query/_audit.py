"""Schema inspector and architectural health audit queries for `pgdorm.codegraph`."""

from dataclasses import dataclass

from pgdorm.codegraph._query._overlay import (
    EDGE_COLS,
    NODE_COLS,
    WorkspaceScope,
    build_overlay_bundle,
    resolve_workspace_scope,
    row_to_symbol_match,
)
from pgdorm.codegraph._query._types import (
    EscapeHatchRef,
    SymbolMatch,
    edge_kind_name,
    is_test_path,
)
from pgdorm.codegraph._schema import EdgeKindType, NodeKindType, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE
from pgdorm.query import select, with_
from pgdorm.runtime import Pool

_SCHEMA_NODE_KINDS: tuple[NodeKindType, ...] = (
    NodeKindType.PG_TABLE,
    NodeKindType.PG_COLUMN,
    NodeKindType.PG_CONSTRAINT,
    NodeKindType.FUNCTION,
    NodeKindType.METHOD,
    NodeKindType.ENTRYPOINT,
    NodeKindType.SQL_SHAPE,
)

_SCHEMA_EDGE_KINDS: tuple[EdgeKindType, ...] = (
    EdgeKindType.CONTAINS,
    EdgeKindType.FK_REFERENCES,
    EdgeKindType.READS_TABLE,
    EdgeKindType.WRITES_TABLE,
    EdgeKindType.READS_COLUMN,
    EdgeKindType.WRITES_COLUMN,
    EdgeKindType.WITHIN_CONTEXT,
    EdgeKindType.USES_ESCAPE_HATCH,
    EdgeKindType.EXECUTES_SHAPE,
)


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
class ForeignKeyInfo:
    """Directed foreign-key relationship between two `PG_TABLE` nodes."""

    column_name: str
    source_table: str
    target_table: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSchemaInfo:
    """Aggregated schema view for one `PG_TABLE`."""

    table: SymbolMatch
    columns: tuple[SymbolMatch, ...]
    constraints: tuple[SymbolMatch, ...]
    outgoing_fks: tuple[ForeignKeyInfo, ...]
    incoming_fks: tuple[ForeignKeyInfo, ...]
    readers: tuple[SymbolMatch, ...]
    writers: tuple[SymbolMatch, ...]
    escape_hatches: tuple[EscapeHatchRef, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaInspectResult:
    """Result returned by `inspect_schema`."""

    repo_key: str
    workspace: str
    indexed: bool
    tables: tuple[TableSchemaInfo, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class UntransactedWriteFinding:
    """Function or method writing to a table outside a transaction context."""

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


def _row_to_edge_view(row: tuple[object, ...]) -> EdgeView:
    return EdgeView(
        file_path=str(row[0]),
        source_key=str(row[1]),
        target_key=str(row[2]),
        edge_kind=edge_kind_name(int(str(row[3]))),
        line=int(str(row[4])),
        confidence=int(str(row[5])),
        detail=str(row[6]),
    )


async def load_effective_graph_slice(
    pool: Pool,
    scope: WorkspaceScope,
    *,
    node_kinds: tuple[NodeKindType, ...],
    edge_kinds: tuple[EdgeKindType, ...],
) -> tuple[dict[str, SymbolMatch], list[EdgeView]]:
    """Fetch filtered effective nodes and edges in a 1-RTT pipeline."""
    bundle = build_overlay_bundle(scope)
    nodes_cte = bundle.nodes
    edges_cte = bundle.edges
    node_exprs = tuple(nodes_cte[col] for col in NODE_COLS)
    edge_exprs = tuple(edges_cte[col] for col in EDGE_COLS)
    async with pool.pipeline() as pipe:
        h_nodes = pipe.add(
            with_(
                nodes_cte,
                query=(
                    select(nodes_cte)
                    .columns(*node_exprs)
                    .where(nodes_cte[SymbolNode.node_kind_type_id].in_any(node_kinds))
                ),
            )
        )
        h_edges = pipe.add(
            with_(
                edges_cte,
                query=(
                    select(edges_cte)
                    .columns(*edge_exprs)
                    .where(edges_cte[SymbolEdge.edge_kind_type_id].in_any(edge_kinds))
                ),
            )
        )
    node_map = {m.symbol_key: m for m in (row_to_symbol_match(r) for r in h_nodes.all())}
    edge_list = [_row_to_edge_view(r) for r in h_edges.all()]
    return node_map, edge_list


def _matches_table_filter(tbl: SymbolMatch, target: str | None) -> bool:
    needle = (target or "").strip().lower()
    if not needle:
        return True
    compact = needle.replace("_", "")
    return (
        needle
        in (
            tbl.name.lower(),
            tbl.qualified_name.lower(),
            tbl.symbol_key.lower(),
        )
        or compact == tbl.name.lower()
        or needle in tbl.qualified_name.lower()
    )


def _dedup_sorted_symbols(items: list[SymbolMatch]) -> tuple[SymbolMatch, ...]:
    unique = {s.symbol_key: s for s in items}
    return tuple(sorted(unique.values(), key=lambda s: (s.file_path, s.start_line, s.name)))


def _collect_table_members(
    tbl: SymbolMatch,
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[list[SymbolMatch], list[SymbolMatch], set[str]]:
    columns: list[SymbolMatch] = []
    constraints: list[SymbolMatch] = []
    col_keys: set[str] = set()
    for edge in edges:
        if edge.source_key != tbl.symbol_key or edge.edge_kind != EdgeKindType.CONTAINS.name:
            continue
        child = node_map.get(edge.target_key)
        if child is None:
            continue
        if child.kind == NodeKindType.PG_COLUMN.name:
            columns.append(child)
            col_keys.add(child.symbol_key)
        elif child.kind == NodeKindType.PG_CONSTRAINT.name:
            constraints.append(child)
    columns.sort(key=lambda c: (c.start_line, c.name))
    constraints.sort(key=lambda c: (c.start_line, c.name))
    return columns, constraints, col_keys


def _collect_table_accessors(
    tbl: SymbolMatch,
    col_keys: set[str],
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[tuple[SymbolMatch, ...], tuple[SymbolMatch, ...], tuple[EscapeHatchRef, ...]]:
    readers: list[SymbolMatch] = []
    writers: list[SymbolMatch] = []
    hatches: list[EscapeHatchRef] = []
    owned = col_keys | {tbl.symbol_key}
    for edge in edges:
        if edge.edge_kind == EdgeKindType.USES_ESCAPE_HATCH.name and edge.source_key in owned:
            hatches.append(
                EscapeHatchRef(target_key=edge.target_key, detail=edge.detail, line=edge.line)
            )
        elif edge.target_key == tbl.symbol_key and edge.edge_kind == EdgeKindType.READS_TABLE.name:
            if (src := node_map.get(edge.source_key)) is not None:
                readers.append(src)
        elif (
            edge.target_key == tbl.symbol_key
            and edge.edge_kind == EdgeKindType.WRITES_TABLE.name
            and (src := node_map.get(edge.source_key)) is not None
        ):
            writers.append(src)
    hatches.sort(key=lambda h: (h.line, h.target_key, h.detail))
    return _dedup_sorted_symbols(readers), _dedup_sorted_symbols(writers), tuple(hatches)


def _fk_info_from_edge(
    edge: EdgeView,
    node_map: dict[str, SymbolMatch],
    *,
    source_table: str,
    target_table: str,
) -> ForeignKeyInfo:
    col_sym = node_map.get(edge.source_key)
    return ForeignKeyInfo(
        column_name=col_sym.name if col_sym else edge.source_key,
        source_table=source_table,
        target_table=target_table,
        detail=edge.detail,
    )


def _collect_table_fks(
    tbl: SymbolMatch,
    col_keys: set[str],
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[tuple[ForeignKeyInfo, ...], tuple[ForeignKeyInfo, ...]]:
    out_fks: list[ForeignKeyInfo] = []
    in_fks: list[ForeignKeyInfo] = []
    for edge in edges:
        if edge.edge_kind != EdgeKindType.FK_REFERENCES.name:
            continue
        if edge.source_key in col_keys:
            tgt_sym = node_map.get(edge.target_key)
            tgt_name = tgt_sym.name if tgt_sym else edge.target_key
            out_fks.append(
                _fk_info_from_edge(edge, node_map, source_table=tbl.name, target_table=tgt_name)
            )
        elif edge.target_key == tbl.symbol_key:
            col_sym = node_map.get(edge.source_key)
            src_tbl = (
                col_sym.qualified_name.rsplit(".", maxsplit=1)[0] if col_sym else edge.source_key
            )
            in_fks.append(
                _fk_info_from_edge(edge, node_map, source_table=src_tbl, target_table=tbl.name)
            )
    out_fks.sort(key=lambda f: (f.column_name, f.target_table))
    in_fks.sort(key=lambda f: (f.source_table, f.column_name))
    return tuple(out_fks), tuple(in_fks)


def _assemble_table_info(
    tbl: SymbolMatch,
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> TableSchemaInfo:
    columns, constraints, col_keys = _collect_table_members(tbl, node_map, edges)
    readers, writers, hatches = _collect_table_accessors(tbl, col_keys, node_map, edges)
    out_fks, in_fks = _collect_table_fks(tbl, col_keys, node_map, edges)
    return TableSchemaInfo(
        table=tbl,
        columns=tuple(columns),
        constraints=tuple(constraints),
        outgoing_fks=out_fks,
        incoming_fks=in_fks,
        readers=readers,
        writers=writers,
        escape_hatches=hatches,
    )


async def inspect_schema(
    pool: Pool,
    target: str | None = None,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> SchemaInspectResult:
    """Inspect `PG_TABLE` models, columns, constraints, FKs, readers, and writers."""
    scope = await resolve_workspace_scope(pool, repo_key=repo_key, workspace=workspace)
    if scope is None:
        return SchemaInspectResult(repo_key=repo_key, workspace=workspace, indexed=False, tables=())
    node_map, edges = await load_effective_graph_slice(
        pool, scope, node_kinds=_SCHEMA_NODE_KINDS, edge_kinds=_SCHEMA_EDGE_KINDS
    )
    tables = [
        sym
        for sym in node_map.values()
        if sym.kind == NodeKindType.PG_TABLE.name and _matches_table_filter(sym, target)
    ]
    tables.sort(key=lambda s: (s.metadata.schema_name, s.qualified_name))
    infos = tuple(_assemble_table_info(tbl, node_map, edges) for tbl in tables)
    return SchemaInspectResult(repo_key=repo_key, workspace=workspace, indexed=True, tables=infos)


def _find_untransacted_writes(
    node_map: dict[str, SymbolMatch],
    edges: list[EdgeView],
) -> tuple[UntransactedWriteFinding, ...]:
    tx_sources = {
        e.source_key
        for e in edges
        if e.edge_kind == EdgeKindType.WITHIN_CONTEXT.name and e.detail == "transaction"
    }
    findings: list[UntransactedWriteFinding] = []
    seen: set[tuple[str, str]] = set()
    for edge in edges:
        if edge.edge_kind != EdgeKindType.WRITES_TABLE.name:
            continue
        if edge.detail == "transaction" or edge.source_key in tx_sources:
            continue
        src = node_map.get(edge.source_key)
        if src is None or src.kind == NodeKindType.SQL_SHAPE.name or is_test_path(src.file_path):
            continue
        key = (src.symbol_key, edge.target_key)
        if key in seen:
            continue
        seen.add(key)
        tgt = node_map.get(edge.target_key)
        findings.append(
            UntransactedWriteFinding(
                source=src,
                target_table=tgt.qualified_name if tgt else edge.target_key,
                line=edge.line,
            )
        )
    findings.sort(key=lambda f: (f.source.file_path, f.line, f.target_table))
    return tuple(findings)


def _find_escape_hatches(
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


def _find_unreferenced_columns(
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
        and sym.symbol_key not in used_cols
    ]
    unused.sort(key=lambda s: (s.file_path, s.start_line, s.name))
    return tuple(unused)


def _find_top_hotspots(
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


async def audit_codegraph(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    hotspot_limit: int = 10,
) -> AuditReport:
    """Run architectural health checks across the effective workspace code graph."""
    scope = await resolve_workspace_scope(pool, repo_key=repo_key, workspace=workspace)
    if scope is None:
        return AuditReport(
            repo_key=repo_key,
            workspace=workspace,
            indexed=False,
            untransacted_writes=(),
            escape_hatches=(),
            unreferenced_columns=(),
            uncovered_sql_shapes=(),
            top_hotspots=(),
        )
    node_map, edges = await load_effective_graph_slice(
        pool, scope, node_kinds=_SCHEMA_NODE_KINDS, edge_kinds=_SCHEMA_EDGE_KINDS
    )
    uncovered_shapes = sorted(
        (
            s
            for s in node_map.values()
            if s.kind == NodeKindType.SQL_SHAPE.name and s.metadata.missed_branches > 0
        ),
        key=lambda s: (-s.metadata.missed_branches, s.name),
    )
    return AuditReport(
        repo_key=repo_key,
        workspace=workspace,
        indexed=True,
        untransacted_writes=_find_untransacted_writes(node_map, edges),
        escape_hatches=_find_escape_hatches(node_map, edges),
        unreferenced_columns=_find_unreferenced_columns(node_map, edges),
        uncovered_sql_shapes=tuple(uncovered_shapes),
        top_hotspots=_find_top_hotspots(node_map, hotspot_limit),
    )
