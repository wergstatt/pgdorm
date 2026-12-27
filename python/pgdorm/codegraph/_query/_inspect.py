"""Symbol inspection, callers/callees pagination, and neighborhood exploration."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm._compat import frozendict
from pgdorm.codegraph._query._outline import (
    fetch_file_sources,
    format_snippet,
    should_include_container_snippet,
)
from pgdorm.codegraph._query._overlay import (
    ResolvedWorkspace,
    effective_ws_ids,
    fetch_nodes_by_keys,
    is_masked_base_row,
    lookup_symbol_candidates,
    node_row_to_match,
    resolve_workspace,
    search_symbols_in_ws,
    select_explore_matches,
)
from pgdorm.codegraph._query._types import (
    EscapeHatchRef,
    NodeDetail,
    PageSpec,
    SymbolMatch,
    WorkspaceScope,
    edge_kind_name,
    filter_by_caller_scope,
    format_explore_block,
    group_neighbors,
)
from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
    EdgeKindType,
    NodeKindType,
    SymbolEdge,
    SymbolNode,
)
from pgdorm.query import select
from pgdorm.runtime import Pool

_CONTAINER_KINDS: frozenset[str] = frozenset(
    {"FILE", "CLASS", "STRUCT", "ENUM", "TRAIT", "PG_TABLE"}
)
_SKIP_NEIGHBOR_EDGES: frozenset[int] = frozenset(
    {
        int(EdgeKindType.CONTAINS),
        int(EdgeKindType.WITHIN_CONTEXT),
        int(EdgeKindType.USES_ESCAPE_HATCH),
    }
)
_NODE_COLS = (
    SymbolNode.symbol_key,
    SymbolNode.name,
    SymbolNode.qualified_name,
    SymbolNode.node_kind_type_id,
    SymbolNode.language_type_id,
    SymbolNode.file_path,
    SymbolNode.start_line,
    SymbolNode.end_line,
    SymbolNode.signature,
    SymbolNode.is_exported,
    SymbolNode.metadata_json,
    SymbolNode.cognitive_complexity,
    SymbolNode.param_count,
    SymbolNode.hotspot_score,
)


def _dedup_symbols(items: Sequence[SymbolMatch]) -> list[SymbolMatch]:
    seen: set[tuple[str, str, int]] = set()
    out: list[SymbolMatch] = []
    for item in items:
        key = (item.symbol_key, item.edge_kind, item.line)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _collect_neighbor_hits(
    ws: ResolvedWorkspace,
    wid: int,
    rows: Sequence[tuple[object, ...]],
    key_set: set[str],
    out: list[tuple[str, str, int]],
) -> None:
    for fp, src, tgt, ek_id, ln in rows:
        ek_int = int(ek_id)  # ty: ignore[invalid-argument-type]
        if is_masked_base_row(ws, wid, str(fp)) or ek_int in _SKIP_NEIGHBOR_EDGES:
            continue
        src_s, tgt_s = str(src), str(tgt)
        peer = src_s if (tgt_s in key_set and src_s not in key_set) else tgt_s
        if peer not in key_set:
            out.append((peer, edge_kind_name(ek_int), int(ln)))  # ty: ignore[invalid-argument-type]


async def _fetch_neighbors(
    pool: Pool | None,
    ws: ResolvedWorkspace | None,
    keys: Sequence[str],
    *,
    incoming: bool,
) -> list[SymbolMatch]:
    if not keys or pool is None or ws is None:
        return []
    key_tuple = tuple(dict.fromkeys(keys))
    key_set = set(key_tuple)
    edge_hits: list[tuple[str, str, int]] = []
    pred = (
        (SymbolEdge.target_key.in_any(key_tuple))
        | (
            (SymbolEdge.edge_kind_type_id == EdgeKindType.FFI_BINDS)
            & SymbolEdge.source_key.in_any(key_tuple)
        )
        if incoming
        else (SymbolEdge.source_key.in_any(key_tuple))
        | (
            (SymbolEdge.edge_kind_type_id == EdgeKindType.FFI_BINDS)
            & SymbolEdge.target_key.in_any(key_tuple)
        )
    )
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolEdge)
            .columns(
                SymbolEdge.file_path,
                SymbolEdge.source_key,
                SymbolEdge.target_key,
                SymbolEdge.edge_kind_type_id,
                SymbolEdge.line,
            )
            .where((SymbolEdge.code_workspace_id == wid) & pred)
        )
        _collect_neighbor_hits(ws, wid, rows, key_set, edge_hits)
    peer_map = await fetch_nodes_by_keys(pool, ws, [p for p, _, _ in edge_hits])
    matches = [
        replace(peer_map[peer], edge_kind=ek, line=ln)
        for peer, ek, ln in edge_hits
        if peer in peer_map
    ]
    return _dedup_symbols(matches)


async def fetch_neighbor_sources(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    file_paths: Sequence[str],
) -> dict[str, str]:
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return {}
    return await fetch_file_sources(pool, ws, file_paths)


async def _fetch_file_outline(
    pool: Pool,
    ws: ResolvedWorkspace,
    file_path: str,
) -> tuple[tuple[SymbolMatch, ...], frozendict[str, int]]:
    by_key: dict[str, SymbolMatch] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolNode)
            .columns(*_NODE_COLS)
            .where(
                (SymbolNode.code_workspace_id == wid)
                & (SymbolNode.file_path == file_path)
                & (SymbolNode.node_kind_type_id != NodeKindType.FILE)
            )
        )
        for row in rows:
            if not is_masked_base_row(ws, wid, str(row[5])):
                sym = node_row_to_match(row)
                by_key[sym.symbol_key] = sym
    members = tuple(sorted(by_key.values(), key=lambda s: (s.start_line, s.name)))
    if not members:
        return (), frozendict()
    m_keys = tuple(m.symbol_key for m in members)
    callers_by_target: dict[str, set[str]] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolEdge)
            .columns(
                SymbolEdge.file_path,
                SymbolEdge.source_key,
                SymbolEdge.target_key,
                SymbolEdge.edge_kind_type_id,
            )
            .where((SymbolEdge.code_workspace_id == wid) & SymbolEdge.target_key.in_any(m_keys))
        )
        for fp, src, tgt, ek_id in rows:
            if is_masked_base_row(ws, wid, str(fp)) or int(ek_id) in _SKIP_NEIGHBOR_EDGES:
                continue
            callers_by_target.setdefault(str(tgt), set()).add(str(src))
    counts = frozendict({k: len(v) for k, v in callers_by_target.items()})
    return members, counts


async def _fetch_container_members(
    pool: Pool,
    ws: ResolvedWorkspace,
    parent_key: str,
) -> tuple[SymbolMatch, ...]:
    child_keys: list[str] = []
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolEdge)
            .columns(SymbolEdge.file_path, SymbolEdge.target_key)
            .where(
                (SymbolEdge.code_workspace_id == wid)
                & (SymbolEdge.source_key == parent_key)
                & (SymbolEdge.edge_kind_type_id == EdgeKindType.CONTAINS)
            )
        )
        for fp, tgt in rows:
            if not is_masked_base_row(ws, wid, str(fp)):
                child_keys.append(str(tgt))
    node_map = await fetch_nodes_by_keys(pool, ws, child_keys)
    return tuple(sorted(node_map.values(), key=lambda s: (s.start_line, s.name)))


async def _fetch_escape_hatches_and_shapes(
    pool: Pool,
    ws: ResolvedWorkspace,
    sym_key: str,
) -> tuple[tuple[SymbolMatch, ...], tuple[EscapeHatchRef, ...]]:
    shape_keys: list[str] = []
    hatches: list[EscapeHatchRef] = []
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolEdge)
            .columns(
                SymbolEdge.file_path,
                SymbolEdge.target_key,
                SymbolEdge.edge_kind_type_id,
                SymbolEdge.line,
                SymbolEdge.detail,
            )
            .where(
                (SymbolEdge.code_workspace_id == wid)
                & (SymbolEdge.source_key == sym_key)
                & SymbolEdge.edge_kind_type_id.in_any(
                    (EdgeKindType.EXECUTES_SQL_SHAPE, EdgeKindType.USES_ESCAPE_HATCH)
                )
            )
        )
        for fp, tgt, ek_id, ln, detail in rows:
            if is_masked_base_row(ws, wid, str(fp)):
                continue
            if int(ek_id) == int(EdgeKindType.EXECUTES_SQL_SHAPE):
                shape_keys.append(str(tgt))
            else:
                hatches.append(
                    EscapeHatchRef(target_key=str(tgt), detail=str(detail), line=int(ln))
                )
    shape_map = await fetch_nodes_by_keys(pool, ws, shape_keys)
    return tuple(shape_map.values()), tuple(hatches)


async def _build_node_detail(
    pool: Pool,
    ws: ResolvedWorkspace,
    sym: SymbolMatch,
    *,
    include_code: bool,
    also_matched: tuple[SymbolMatch, ...] = (),
    max_snippet_lines: int = 120,
    pad_short: bool = False,
) -> NodeDetail:
    is_container = sym.kind in _CONTAINER_KINDS
    members: tuple[SymbolMatch, ...] = ()
    member_counts: frozendict[str, int] = frozendict()
    if sym.kind == "FILE":
        members, member_counts = await _fetch_file_outline(pool, ws, sym.file_path)
    elif is_container:
        members = await _fetch_container_members(pool, ws, sym.symbol_key)

    want_snip = include_code and (should_include_container_snippet(sym) if is_container else True)
    snippet = ""
    if want_snip:
        srcs = await fetch_file_sources(pool, ws, (sym.file_path,))
        snippet = format_snippet(
            srcs.get(sym.file_path, ""),
            sym.start_line,
            sym.end_line,
            max_lines=max_snippet_lines,
            pad_short=pad_short,
        )
    callers = tuple(await _fetch_neighbors(pool, ws, (sym.symbol_key,), incoming=True))
    callees = tuple(await _fetch_neighbors(pool, ws, (sym.symbol_key,), incoming=False))
    sql_shapes, hatches = await _fetch_escape_hatches_and_shapes(pool, ws, sym.symbol_key)
    return NodeDetail(
        symbol=sym,
        snippet=snippet,
        members=members,
        callers=callers,
        callees=callees,
        is_container=is_container,
        sql_shapes=sql_shapes,
        escape_hatches=hatches,
        member_caller_counts=member_counts,
        also_matched=also_matched,
    )


async def get_node(
    pool: Pool,
    symbol: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    include_code: bool = True,
) -> NodeDetail | None:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return None
    candidates = await lookup_symbol_candidates(pool, ws, symbol)
    if not candidates:
        return None
    return await _build_node_detail(
        pool,
        ws,
        candidates[0],
        include_code=include_code,
        also_matched=tuple(candidates[1:6]),
    )


def _paginate_grouped(
    items: Sequence[SymbolMatch],
    page: PageSpec | None,
) -> tuple[list[SymbolMatch], int]:
    grouped = group_neighbors(items)
    total = len(grouped)
    if page is None:
        return list(items), total
    page_keys = {g.symbol.symbol_key for g in grouped[page.offset : page.offset + page.limit]}
    return [i for i in items if i.symbol_key in page_keys], total


async def find_callers(
    pool: Pool,
    symbol: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec | None = None,
    caller_scope: str = "all",
) -> tuple[list[SymbolMatch], int]:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return [], 0
    candidates = await lookup_symbol_candidates(pool, ws, symbol)
    if not candidates:
        return [], 0
    raw = await _fetch_neighbors(pool, ws, (candidates[0].symbol_key,), incoming=True)
    scoped = filter_by_caller_scope(raw, caller_scope)
    return _paginate_grouped(scoped, page)


async def find_callees(
    pool: Pool,
    symbol: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    page: PageSpec | None = None,
) -> tuple[list[SymbolMatch], int]:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return [], 0
    candidates = await lookup_symbol_candidates(pool, ws, symbol)
    if not candidates:
        return [], 0
    raw = await _fetch_neighbors(pool, ws, (candidates[0].symbol_key,), incoming=False)
    return _paginate_grouped(raw, page)


async def explore_area(
    pool: Pool,
    query: str,
    *,
    scope: WorkspaceScope,
    limit: int = 5,
    include_docs: bool = False,
    include_tests: bool = False,
) -> str:
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return f"CodeGraph for repo '{scope.repo_key}' is not indexed yet."
    matches = await search_symbols_in_ws(pool, ws, query)
    chosen = select_explore_matches(
        matches, limit, include_docs=include_docs, include_tests=include_tests
    )
    if not chosen:
        return f"No symbols matched {query!r} in {scope.repo_key}/{scope.workspace}."
    blocks: list[str] = [f"# Explore '{query}' ({len(chosen)} of {len(matches)} match(es))"]
    for sym in chosen:
        det = await _build_node_detail(
            pool, ws, sym, include_code=True, max_snippet_lines=35, pad_short=True
        )
        blocks.append("")
        blocks.append(format_explore_block(det))
    return "\n".join(blocks)
