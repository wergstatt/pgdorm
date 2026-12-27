"""ORM schema inspector and live architectural audit query orchestration."""

from collections.abc import Mapping, Sequence

from pgdorm.codegraph._query._audit_checks import (
    EdgeView,
    _camel_to_snake,
    find_duplicate_tables,
    find_live_models_in_migrations,
    find_untransacted_writes,
)
from pgdorm.codegraph._query._models import (
    AuditReport,
    EscapeHatchFinding,
    EscapeHatchRef,
    ForeignKeyInfo,
    SchemaInspectResult,
    SymbolMatch,
    TableSchemaInfo,
)
from pgdorm.codegraph._query._overlay import (
    load_effective_edges,
    load_effective_nodes,
    resolve_workspace,
)
from pgdorm.codegraph._schema import BASE_WORKSPACE
from pgdorm.runtime import Pool


def _matches_table_filter(sym: SymbolMatch, target: str) -> bool:
    needle = target.strip().lower()
    if not needle:
        return True
    q_low = sym.qualified_name.lower()
    return needle in (sym.name.lower(), _camel_to_snake(sym.name), q_low) or q_low.endswith(
        f".{needle}"
    )


def _to_edge_views(
    raw_edges: Sequence[tuple[str, str, str, str, int, int, str]],
) -> list[EdgeView]:
    return [
        EdgeView(
            file_path=fp,
            source_key=src,
            target_key=tgt,
            edge_kind=ek,
            line=ln,
            confidence=conf,
            detail=detail,
        )
        for fp, src, tgt, ek, ln, conf, detail in raw_edges
    ]


def _build_col_to_table_map(
    nodes: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> dict[str, str]:
    col_to_tbl: dict[str, str] = {}
    for e in edges:
        if (
            e.edge_kind == "CONTAINS"
            and e.source_key in nodes
            and nodes[e.source_key].kind == "PG_TABLE"
        ):
            col_to_tbl[e.target_key] = nodes[e.source_key].qualified_name
    return col_to_tbl


def _collect_table_fks(
    tbl: SymbolMatch,
    col_keys: set[str],
    nodes: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> tuple[tuple[ForeignKeyInfo, ...], tuple[ForeignKeyInfo, ...]]:
    col_to_tbl = _build_col_to_table_map(nodes, edges)
    out_fks: list[ForeignKeyInfo] = []
    in_fks: list[ForeignKeyInfo] = []
    for e in edges:
        if e.edge_kind != "FK_REFERENCES":
            continue
        col_sym = nodes.get(e.source_key)
        col_name = col_sym.name if col_sym else e.source_key
        if e.source_key in col_keys:
            tgt_sym = nodes.get(e.target_key)
            out_fks.append(
                ForeignKeyInfo(
                    column_name=col_name,
                    source_table=tbl.qualified_name,
                    target_table=tgt_sym.qualified_name if tgt_sym else e.target_key,
                    detail=e.detail,
                )
            )
        if e.target_key == tbl.symbol_key:
            src_tbl = col_to_tbl.get(e.source_key, e.source_key.rsplit(".", maxsplit=1)[0])
            in_fks.append(
                ForeignKeyInfo(
                    column_name=col_name,
                    source_table=src_tbl,
                    target_table=tbl.qualified_name,
                    detail=e.detail,
                )
            )
    return tuple(out_fks), tuple(in_fks)


def _record_non_shape(
    key: str, nodes: Mapping[str, SymbolMatch], target: dict[str, SymbolMatch]
) -> None:
    if (sym := nodes.get(key)) is not None and sym.kind != "SQL_SHAPE":
        target[sym.symbol_key] = sym


def _collect_table_access(
    tbl: SymbolMatch,
    col_keys: set[str],
    nodes: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> tuple[tuple[SymbolMatch, ...], tuple[SymbolMatch, ...], tuple[EscapeHatchRef, ...]]:
    readers: dict[str, SymbolMatch] = {}
    writers: dict[str, SymbolMatch] = {}
    hatches: list[EscapeHatchRef] = []
    for e in edges:
        if e.edge_kind == "READS_TABLE" and e.target_key == tbl.symbol_key:
            _record_non_shape(e.source_key, nodes, readers)
        elif e.edge_kind == "WRITES_TABLE" and e.target_key == tbl.symbol_key:
            _record_non_shape(e.source_key, nodes, writers)
        elif e.edge_kind == "USES_ESCAPE_HATCH" and (
            e.source_key == tbl.symbol_key or e.source_key in col_keys
        ):
            hatches.append(EscapeHatchRef(target_key=e.target_key, detail=e.detail, line=e.line))
    return (
        tuple(sorted(readers.values(), key=lambda s: (s.file_path, s.start_line))),
        tuple(sorted(writers.values(), key=lambda s: (s.file_path, s.start_line))),
        tuple(hatches),
    )


def _build_table_info(
    tbl: SymbolMatch,
    nodes: Mapping[str, SymbolMatch],
    edges: Sequence[EdgeView],
) -> TableSchemaInfo:
    child_keys = {
        e.target_key for e in edges if e.edge_kind == "CONTAINS" and e.source_key == tbl.symbol_key
    }
    cols = tuple(
        sorted(
            (nodes[k] for k in child_keys if k in nodes and nodes[k].kind == "PG_COLUMN"),
            key=lambda s: s.start_line,
        )
    )
    col_keys = {c.symbol_key for c in cols}
    constraints = tuple(
        sorted(
            (nodes[k] for k in child_keys if k in nodes and nodes[k].kind == "PG_CONSTRAINT"),
            key=lambda s: s.start_line,
        )
    )
    out_fks, in_fks = _collect_table_fks(tbl, col_keys, nodes, edges)
    readers, writers, hatches = _collect_table_access(tbl, col_keys, nodes, edges)
    return TableSchemaInfo(
        table=tbl,
        columns=cols,
        constraints=constraints,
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
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return SchemaInspectResult(repo_key=repo_key, workspace=workspace, indexed=False, tables=())
    nodes = await load_effective_nodes(pool, ws)
    edges = _to_edge_views(await load_effective_edges(pool, ws))
    pg_tables = sorted(
        (
            sym
            for sym in nodes.values()
            if sym.kind == "PG_TABLE" and (not target or _matches_table_filter(sym, target))
        ),
        key=lambda s: (s.metadata.schema_name or "public", s.name, s.file_path),
    )
    infos = tuple(_build_table_info(tbl, nodes, edges) for tbl in pg_tables)
    return SchemaInspectResult(repo_key=repo_key, workspace=workspace, indexed=True, tables=infos)


async def audit_codegraph(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> AuditReport:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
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
    nodes = await load_effective_nodes(pool, ws)
    edges = _to_edge_views(await load_effective_edges(pool, ws))
    untx = find_untransacted_writes(nodes, edges)
    dups = find_duplicate_tables(nodes)
    migs = find_live_models_in_migrations(nodes, edges)

    hatches = tuple(
        EscapeHatchFinding(
            source_name=(
                nodes[e.source_key].qualified_name if e.source_key in nodes else e.source_key
            ),
            file_path=e.file_path,
            line=e.line,
            hatch_target=e.target_key,
            reason=e.detail,
        )
        for e in edges
        if e.edge_kind == "USES_ESCAPE_HATCH"
    )
    ref_cols = {
        e.target_key
        for e in edges
        if e.edge_kind in ("READS_COLUMN", "WRITES_COLUMN", "REFERENCES")
    }
    unreferenced_cols = tuple(
        sorted(
            (
                sym
                for sym in nodes.values()
                if sym.kind == "PG_COLUMN"
                and not sym.metadata.is_pk
                and not sym.metadata.is_fk
                and sym.symbol_key not in ref_cols
            ),
            key=lambda s: (s.file_path, s.start_line),
        )
    )
    uncovered_shapes = tuple(
        sorted(
            (
                sym
                for sym in nodes.values()
                if sym.kind == "SQL_SHAPE" and sym.metadata.missed_branches > 0
            ),
            key=lambda s: (-s.metadata.missed_branches, s.name),
        )
    )
    hotspots = tuple(
        sorted(
            (
                sym
                for sym in nodes.values()
                if sym.hotspot_score is not None and sym.hotspot_score > 0
            ),
            key=lambda s: (-(s.hotspot_score or 0), s.qualified_name),
        )[:20]
    )
    return AuditReport(
        repo_key=repo_key,
        workspace=workspace,
        indexed=True,
        untransacted_writes=untx,
        escape_hatches=hatches,
        unreferenced_columns=unreferenced_cols,
        uncovered_sql_shapes=uncovered_shapes,
        top_hotspots=hotspots,
        duplicate_tables=dups,
        live_models_in_migrations=migs,
    )
