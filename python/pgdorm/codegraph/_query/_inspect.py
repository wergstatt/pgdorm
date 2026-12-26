"""Read queries for status, search, node details, neighborhood, and area exploration."""

from collections.abc import Sequence
from typing import Literal

from pgdorm._compat import frozendict
from pgdorm.codegraph._query._outline import (
    DEFAULT_SNIPPET,
    EXPLORE_SNIPPET,
    SnippetSpec,
    fetch_escape_hatches,
    fetch_file_sources,
    load_detail_body,
)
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
    CallerScope,
    GraphStatus,
    NodeDetail,
    PageSpec,
    SymbolMatch,
    filter_by_caller_scope,
    format_explore_block,
    group_neighbors,
    normalize_rel_path,
)
from pgdorm.codegraph._schema import GraphFile, NodeKindType, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE, WorkspaceScope
from pgdorm.model import ColBase, ExprBase, plainto_tsquery, ts_rank
from pgdorm.query import count, select, with_
from pgdorm.runtime import Pool

_EXPLORE_FETCH_LIMIT = 20
_DEFAULT_SEARCH_PAGE = PageSpec(limit=20, offset=0)
_DEFAULT_NEIGHBOR_PAGE = PageSpec(limit=50, offset=0)


def _node_exprs(bundle: OverlayBundle) -> tuple[ColBase | ExprBase, ...]:
    return tuple(bundle.nodes[col] for col in NODE_COLS)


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
    file_key = f"file:{normalize_rel_path(needle)}"
    key_candidates = (needle,) if needle == file_key else (needle, file_key)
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
                .where(n_key.in_any(key_candidates) | (n_qname == needle) | (n_name == needle))
            ),
        )
    )
    if not rows and ("." in needle or "::" in needle):
        sep = "::" if "::" in needle else "."
        suffix_pat = f"%{sep}{escape_like(needle)}"
        rows = await pool.all(
            with_(
                nodes,
                query=select(nodes).columns(*_node_exprs(bundle)).where(n_qname.like(suffix_pat)),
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
    snippet_spec: SnippetSpec = DEFAULT_SNIPPET,
    also_matched: tuple[SymbolMatch, ...] = (),
) -> NodeDetail:
    kind_id = int(NodeKindType[target.kind])
    is_container = kind_id in CONTAINER_KIND_IDS
    snippet = ""
    members: tuple[SymbolMatch, ...] = ()
    member_counts: frozendict[str, int] = frozendict()
    if include_code:
        snippet, members, member_counts = await load_detail_body(
            pool, bundle, target, is_container=is_container, snippet_spec=snippet_spec
        )
    callers = tuple(await _fetch_neighbors(pool, bundle, (target.symbol_key,), incoming=True))
    raw_callees = await _fetch_neighbors(pool, bundle, (target.symbol_key,), incoming=False)
    sql_shapes = tuple(c for c in raw_callees if c.kind == NodeKindType.SQL_SHAPE.name)
    callees = tuple(c for c in raw_callees if c.kind != NodeKindType.SQL_SHAPE.name)
    escape_hatches = await fetch_escape_hatches(pool, bundle, target.symbol_key)
    return NodeDetail(
        symbol=target,
        snippet=snippet,
        members=members,
        callers=callers,
        callees=callees,
        is_container=is_container,
        sql_shapes=sql_shapes,
        escape_hatches=escape_hatches,
        member_caller_counts=member_counts,
        also_matched=also_matched,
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
    return await _build_node_detail(
        pool,
        bundle,
        focals[0],
        include_code=include_code,
        also_matched=tuple(focals[1:6]),
    )


async def _find_direction(
    pool: Pool,
    symbol_or_name: str,
    *,
    scope: WorkspaceScope,
    incoming: bool,
    page: PageSpec,
    caller_scope: CallerScope = "all",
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
    filtered = filter_by_caller_scope(items, caller_scope)
    groups = group_neighbors(filtered)
    total = len(groups)
    selected_keys = {
        (g.symbol.file_path, g.symbol.symbol_key, g.symbol.edge_kind)
        for g in groups[page.offset : page.offset + max(0, page.limit)]
    }
    paged = [m for m in filtered if (m.file_path, m.symbol_key, m.edge_kind) in selected_keys]
    return paged, total


async def find_callers(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec = _DEFAULT_NEIGHBOR_PAGE,
    caller_scope: CallerScope = "all",
) -> tuple[list[SymbolMatch], int]:
    return await _find_direction(
        pool, symbol_or_name, scope=WorkspaceScope(repo_key=repo_key, workspace=workspace),
        incoming=True, page=page, caller_scope=caller_scope,
    )  # fmt: skip


async def find_callees(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec = _DEFAULT_NEIGHBOR_PAGE,
    caller_scope: CallerScope = "all",
) -> tuple[list[SymbolMatch], int]:
    return await _find_direction(
        pool, symbol_or_name, scope=WorkspaceScope(repo_key=repo_key, workspace=workspace),
        incoming=False, page=page, caller_scope=caller_scope,
    )  # fmt: skip


async def fetch_neighbor_sources(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    file_paths: Sequence[str],
) -> dict[str, str]:
    """Load source texts for neighbor callsite snippet rendering."""
    resolved = await resolve_workspace_scope(pool, scope)
    if resolved is None:
        return {}
    return await fetch_file_sources(pool, build_overlay_bundle(resolved), file_paths)


async def explore_area(
    pool: Pool,
    query: str,
    *,
    scope: WorkspaceScope,
    limit: int = 5,
    surface: Literal["cli", "mcp"] = "cli",
    include_docs: bool = False,
    include_tests: bool = False,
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
    selected = select_explore_matches(
        matches, limit, include_docs=include_docs, include_tests=include_tests
    )
    bundle = build_overlay_bundle(resolved)
    sections = [
        format_explore_block(
            await _build_node_detail(
                pool, bundle, sym, include_code=True, snippet_spec=EXPLORE_SNIPPET
            )
        )
        for sym in selected
    ]
    header = (
        f"Explore {query!r} in {scope.repo_key} ({scope.workspace}): "
        f"showing {len(selected)} of {total}"
    )
    return f"{header}\n\n" + "\n\n".join(sections)
