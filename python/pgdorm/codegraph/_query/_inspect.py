"""Read queries for status, search, node details, neighborhood, and area exploration."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.codegraph._query._overlay import (
    NODE_COLS,
    OverlayBundle,
    ResolvedWorkspace,
    build_overlay_bundle,
    escape_like,
    resolve_workspace_scope,
    row_to_neighbor_match,
    row_to_symbol_match,
    select_explore_matches,
    symbol_sort_key,
)
from pgdorm.codegraph._query._types import (
    CONTAINER_KIND_IDS,
    NEIGHBORHOOD_EDGE_IDS,
    EscapeHatchRef,
    GraphStatus,
    NodeDetail,
    PageSpec,
    SymbolMatch,
    format_explore_block,
)
from pgdorm.codegraph._schema import EdgeKindType, GraphFile, NodeKindType, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE, WorkspaceScope
from pgdorm.model import ColBase, ExprBase, plainto_tsquery, ts_rank
from pgdorm.query import count, select, with_
from pgdorm.runtime import Pool

_MAX_SNIPPET_LINES = 120
_EXPLORE_SNIPPET_LINES = 35
_EXPLORE_FETCH_LIMIT = 20
_DEFAULT_SEARCH_PAGE = PageSpec(limit=20, offset=0)
_DEFAULT_NEIGHBOR_PAGE = PageSpec(limit=50, offset=0)


@dataclass(frozen=True, kw_only=True, slots=True)
class _SnippetSpec:
    max_lines: int = _MAX_SNIPPET_LINES
    pad_short: bool = False


_DEFAULT_SNIPPET = _SnippetSpec()
_EXPLORE_SNIPPET = _SnippetSpec(max_lines=_EXPLORE_SNIPPET_LINES, pad_short=True)


def _node_exprs(bundle: OverlayBundle) -> tuple[ColBase | ExprBase, ...]:
    return tuple(bundle.nodes[col] for col in NODE_COLS)


def _format_snippet(
    source_text: str,
    start_line: int,
    end_line: int,
    *,
    max_lines: int = _MAX_SNIPPET_LINES,
    pad_short: bool = False,
) -> str:
    if not source_text:
        return ""
    lines = source_text.splitlines()
    if start_line > len(lines):
        return ""
    span = max(1, end_line - start_line + 1)
    pad = 2 if pad_short and span <= 3 else 0
    lo = max(1, start_line - pad)
    hi = min(len(lines), max(start_line, end_line) + pad, lo + max_lines - 1)
    numbered = [f"{ln:>4}| {lines[ln - 1]}" for ln in range(lo, hi + 1)]
    if end_line > hi:
        numbered.append(f"... ({end_line - hi} more lines)")
    return "\n".join(numbered)


def _dedup_symbols(items: Sequence[SymbolMatch]) -> list[SymbolMatch]:
    seen: set[tuple[str, str, int]] = set()
    out: list[SymbolMatch] = []
    for item in items:
        key = (item.symbol_key, item.edge_kind, item.line)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


async def resolve_focal_symbols(
    pool: Pool,
    scope: ResolvedWorkspace,
    symbol_or_name: str,
) -> list[SymbolMatch]:
    needle = symbol_or_name.strip()
    if not needle:
        return []
    bundle = build_overlay_bundle(scope)
    nodes = bundle.nodes
    n_key = nodes[SymbolNode.symbol_key]
    n_qname = nodes[SymbolNode.qualified_name]
    n_name = nodes[SymbolNode.name]
    rows = await pool.all(
        with_(
            nodes,
            query=(
                select(nodes)
                .columns(*_node_exprs(bundle))
                .where((n_key == needle) | (n_qname == needle) | (n_name == needle))
            ),
        )
    )
    matches = [row_to_symbol_match(r) for r in rows]
    matches.sort(key=lambda s: symbol_sort_key(s, focal_query=needle))
    return matches


async def _fetch_neighbors(
    pool: Pool,
    bundle: OverlayBundle,
    focal_keys: Sequence[str],
    *,
    incoming: bool,
) -> list[SymbolMatch]:
    if not focal_keys:
        return []
    nodes = bundle.nodes
    edges = bundle.edges
    anchor_col = edges[SymbolEdge.target_key] if incoming else edges[SymbolEdge.source_key]
    peer_col = edges[SymbolEdge.source_key] if incoming else edges[SymbolEdge.target_key]
    rows = await pool.all(
        with_(
            nodes,
            edges,
            query=(
                select(edges)
                .join_cte(nodes, peer_col, nodes[SymbolNode.symbol_key])
                .columns(
                    *_node_exprs(bundle),
                    edges[SymbolEdge.edge_kind_type_id],
                    edges[SymbolEdge.line],
                )
                .where(
                    anchor_col.in_any(tuple(focal_keys))
                    & edges[SymbolEdge.edge_kind_type_id].in_any(NEIGHBORHOOD_EDGE_IDS)
                )
            ),
        )
    )
    items = _dedup_symbols([row_to_neighbor_match(r) for r in rows])
    items.sort(key=symbol_sort_key)
    return items


async def _fetch_members(
    pool: Pool,
    bundle: OverlayBundle,
    owner_key: str,
) -> list[SymbolMatch]:
    nodes = bundle.nodes
    edges = bundle.edges
    rows = await pool.all(
        with_(
            nodes,
            edges,
            query=(
                select(edges)
                .join_cte(nodes, edges[SymbolEdge.target_key], nodes[SymbolNode.symbol_key])
                .columns(*_node_exprs(bundle))
                .where(
                    (edges[SymbolEdge.source_key] == owner_key)
                    & (edges[SymbolEdge.edge_kind_type_id] == EdgeKindType.CONTAINS)
                )
            ),
        )
    )
    members = [row_to_symbol_match(r) for r in rows]
    members.sort(key=lambda s: (s.start_line, s.name))
    return members


async def _fetch_file_source(pool: Pool, bundle: OverlayBundle, file_path: str) -> str:
    files = bundle.files
    row = await pool.one_or_none(
        with_(
            files,
            query=(
                select(files)
                .columns(files[GraphFile.source_text])
                .where(files[GraphFile.file_path] == file_path)
                .limit(1)
            ),
        )
    )
    return str(row[0]) if row is not None else ""


async def codegraph_status(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> GraphStatus:
    scope = await resolve_workspace_scope(
        pool, WorkspaceScope(repo_key=repo_key, workspace=workspace)
    )
    if scope is None:
        return GraphStatus(
            repo_key=repo_key,
            root_path="",
            workspace=workspace,
            is_base=workspace == BASE_WORKSPACE,
            indexed=False,
            file_count=0,
            node_count=0,
            edge_count=0,
            overlay_file_count=0,
            tombstone_count=0,
        )

    bundle = build_overlay_bundle(scope)
    async with pool.pipeline() as pipe:
        h_files = pipe.add(with_(bundle.files, query=select(bundle.files).columns(count())))
        h_nodes = pipe.add(with_(bundle.nodes, query=select(bundle.nodes).columns(count())))
        h_edges = pipe.add(with_(bundle.edges, query=select(bundle.edges).columns(count())))
        if scope.fallback_to_base:
            h_ov = None
            h_tomb = None
        else:
            h_ov = pipe.add(
                select(GraphFile).columns(count()).where(GraphFile.code_workspace_id == scope.ws_id)
            )
            h_tomb = pipe.add(
                select(GraphFile)
                .columns(count())
                .where((GraphFile.code_workspace_id == scope.ws_id) & GraphFile.is_tombstone)
            )

    return GraphStatus(
        repo_key=scope.repo_key, root_path=scope.root_path, workspace=scope.workspace,
        is_base=scope.is_base, indexed=True, file_count=int(h_files.one()[0]),
        node_count=int(h_nodes.one()[0]), edge_count=int(h_edges.one()[0]),
        overlay_file_count=0 if h_ov is None else int(h_ov.one()[0]),
        tombstone_count=0 if h_tomb is None else int(h_tomb.one()[0]),
        fallback_to_base=scope.fallback_to_base,
    )  # fmt: skip


async def _fetch_escape_hatches(
    pool: Pool,
    bundle: OverlayBundle,
    owner_key: str,
) -> tuple[EscapeHatchRef, ...]:
    edges = bundle.edges
    rows = await pool.all(
        with_(
            edges,
            query=(
                select(edges)
                .columns(
                    edges[SymbolEdge.target_key],
                    edges[SymbolEdge.detail],
                    edges[SymbolEdge.line],
                )
                .where(
                    (edges[SymbolEdge.source_key] == owner_key)
                    & (edges[SymbolEdge.edge_kind_type_id] == EdgeKindType.USES_ESCAPE_HATCH)
                )
            ),
        )
    )
    items = [
        EscapeHatchRef(target_key=str(r[0]), detail=str(r[1]), line=int(str(r[2]))) for r in rows
    ]
    items.sort(key=lambda h: (h.line, h.target_key, h.detail))
    return tuple(items)


async def search_symbols(
    pool: Pool,
    query: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec = _DEFAULT_SEARCH_PAGE,
) -> tuple[list[SymbolMatch], int]:
    needle = query.strip()
    if not needle:
        return [], 0
    scope = await resolve_workspace_scope(
        pool, WorkspaceScope(repo_key=repo_key, workspace=workspace)
    )
    if scope is None:
        return [], 0
    bundle = build_overlay_bundle(scope)
    nodes = bundle.nodes
    pattern = f"%{escape_like(needle)}%"
    tsq = plainto_tsquery(needle, config="simple")
    n_cols = len(NODE_COLS)
    rows = await pool.all(
        with_(
            nodes,
            query=(
                select(nodes)
                .columns(
                    *_node_exprs(bundle),
                    ts_rank(nodes[SymbolNode.search_tsv], tsq).alias("fts_rank"),
                )
                .where(
                    nodes[SymbolNode.search_tsv].ts_match(tsq)
                    | nodes[SymbolNode.name].ilike(pattern)
                    | nodes[SymbolNode.qualified_name].ilike(pattern)
                    | nodes[SymbolNode.file_path].ilike(pattern)
                )
            ),
        )
    )
    ranked = [(row_to_symbol_match(r[:n_cols]), float(str(r[n_cols]))) for r in rows]
    ranked.sort(
        key=lambda pair: (
            symbol_sort_key(pair[0], focal_query=needle)[0],
            -pair[1],
            *symbol_sort_key(pair[0], focal_query=needle)[1:],
        )
    )
    matches = [pair[0] for pair in ranked]
    total = len(matches)
    return matches[page.offset : page.offset + max(0, page.limit)], total


async def _build_node_detail(
    pool: Pool,
    bundle: OverlayBundle,
    target: SymbolMatch,
    *,
    include_code: bool,
    snippet_spec: _SnippetSpec = _DEFAULT_SNIPPET,
) -> NodeDetail:
    kind_id = int(NodeKindType[target.kind])
    is_container = kind_id in CONTAINER_KIND_IDS
    snippet = ""
    members: tuple[SymbolMatch, ...] = ()
    if include_code:
        if is_container:
            members = tuple(await _fetch_members(pool, bundle, target.symbol_key))
        else:
            source_text = await _fetch_file_source(pool, bundle, target.file_path)
            snippet = _format_snippet(
                source_text, target.start_line, target.end_line,
                max_lines=snippet_spec.max_lines, pad_short=snippet_spec.pad_short,
            )  # fmt: skip
    callers = tuple(await _fetch_neighbors(pool, bundle, (target.symbol_key,), incoming=True))
    raw_callees = await _fetch_neighbors(pool, bundle, (target.symbol_key,), incoming=False)
    sql_shapes = tuple(c for c in raw_callees if c.kind == NodeKindType.SQL_SHAPE.name)
    callees = tuple(c for c in raw_callees if c.kind != NodeKindType.SQL_SHAPE.name)
    escape_hatches = await _fetch_escape_hatches(pool, bundle, target.symbol_key)
    return NodeDetail(
        symbol=target,
        snippet=snippet,
        members=members,
        callers=callers,
        callees=callees,
        is_container=is_container,
        sql_shapes=sql_shapes,
        escape_hatches=escape_hatches,
    )


async def get_node(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    include_code: bool = True,
) -> NodeDetail | None:
    scope = await resolve_workspace_scope(
        pool, WorkspaceScope(repo_key=repo_key, workspace=workspace)
    )
    if scope is None:
        return None
    focals = await resolve_focal_symbols(pool, scope, symbol_or_name)
    if not focals:
        return None
    bundle = build_overlay_bundle(scope)
    return await _build_node_detail(pool, bundle, focals[0], include_code=include_code)


async def _find_direction(
    pool: Pool,
    symbol_or_name: str,
    *,
    scope: WorkspaceScope,
    incoming: bool,
    page: PageSpec,
) -> tuple[list[SymbolMatch], int]:
    resolved = await resolve_workspace_scope(pool, scope)
    if resolved is None:
        return [], 0
    focals = await resolve_focal_symbols(pool, resolved, symbol_or_name)
    if not focals:
        return [], 0
    bundle = build_overlay_bundle(resolved)
    items = await _fetch_neighbors(
        pool,
        bundle,
        tuple(s.symbol_key for s in focals),
        incoming=incoming,
    )
    total = len(items)
    return items[page.offset : page.offset + max(0, page.limit)], total


async def find_callers(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec = _DEFAULT_NEIGHBOR_PAGE,
) -> tuple[list[SymbolMatch], int]:
    return await _find_direction(
        pool, symbol_or_name, scope=WorkspaceScope(repo_key=repo_key, workspace=workspace),
        incoming=True, page=page,
    )  # fmt: skip


async def find_callees(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec = _DEFAULT_NEIGHBOR_PAGE,
) -> tuple[list[SymbolMatch], int]:
    return await _find_direction(
        pool, symbol_or_name, scope=WorkspaceScope(repo_key=repo_key, workspace=workspace),
        incoming=False, page=page,
    )  # fmt: skip


async def explore_area(
    pool: Pool,
    query: str,
    *,
    scope: WorkspaceScope,
    limit: int = 5,
    surface: Literal["cli", "mcp"] = "cli",
) -> str:
    resolved = await resolve_workspace_scope(pool, scope)
    if resolved is None:
        hint = "pgdorm-codegraph sync" if surface == "cli" else "pgdorm_cg_search"
        return (
            f"Repository {scope.repo_key!r} (workspace {scope.workspace!r}) is not indexed yet. "
            f"Run `{hint}` to populate or inspect the code graph."
        )
    matches, total = await search_symbols(
        pool, query, repo_key=scope.repo_key, workspace=scope.workspace,
        page=PageSpec(limit=max(limit, _EXPLORE_FETCH_LIMIT)),
    )  # fmt: skip
    if not matches:
        return f"No symbols matched {query!r} in {scope.repo_key!r} ({scope.workspace})."
    selected = select_explore_matches(matches, limit)
    bundle = build_overlay_bundle(resolved)
    sections = [
        format_explore_block(
            await _build_node_detail(
                pool, bundle, sym, include_code=True, snippet_spec=_EXPLORE_SNIPPET
            )
        )
        for sym in selected
    ]
    header = (
        f"Explore {query!r} in {scope.repo_key} ({scope.workspace}): "
        f"showing {len(selected)} of {total}"
    )
    return f"{header}\n\n" + "\n\n".join(sections)
