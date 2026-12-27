"""CoW overlay workspace resolution, PG-native counts, and subword OR-ranked FTS search."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._explore_fmt import (
    select_explore_matches,
    symbol_sort_key,
    tokenize_search_query,
)
from pgdorm.codegraph._query._models import (
    GraphStatus,
    SymbolMatch,
    edge_kind_name,
    kind_name,
    language_name,
)
from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
    CodeRepo,
    CodeWorkspace,
    GraphFile,
    SymbolEdge,
    SymbolNode,
    symbol_meta_from_raw,
)
from pgdorm.model import BoolPredicate, to_tsquery, ts_rank_cd
from pgdorm.query import count, select
from pgdorm.runtime import Pool

_select_explore_matches = select_explore_matches
_symbol_sort_key = symbol_sort_key
_tokenize_search_query = tokenize_search_query


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedWorkspace:
    repo_id: int
    repo_key: str
    root_path: str
    workspace: str
    ws_id: int
    base_ws_id: int | None
    is_base: bool
    fallback_to_base: bool
    overlay_paths: frozenset[str]
    tombstones: frozenset[str]


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def node_row_to_match(row: Sequence[object]) -> SymbolMatch:
    raw_kind, raw_lang, raw_start, raw_end = row[3], row[4], row[6], row[7]
    assert (
        isinstance(raw_kind, int)
        and isinstance(raw_lang, int)
        and isinstance(raw_start, int)
        and isinstance(raw_end, int)
    )
    return SymbolMatch(
        symbol_key=str(row[0]),
        name=str(row[1]),
        qualified_name=str(row[2]),
        kind=kind_name(int(raw_kind)),
        language=language_name(int(raw_lang)),
        file_path=str(row[5]),
        start_line=int(raw_start),
        end_line=int(raw_end),
        signature=str(row[8]),
        is_exported=bool(row[9]),
        metadata=symbol_meta_from_raw(row[10]),
        cognitive_complexity=int(row[11]) if isinstance(row[11], int) else None,
        param_count=int(row[12]) if isinstance(row[12], int) else None,
        hotspot_score=int(row[13]) if isinstance(row[13], int) else None,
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


async def resolve_workspace(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> ResolvedWorkspace | None:
    repo_row = await pool.one_or_none(
        select(CodeRepo)
        .columns(CodeRepo.code_repo_id, CodeRepo.root_path)
        .where(CodeRepo.repo_key == repo_key)
    )
    if repo_row is None:
        return None
    repo_id, root_path = int(repo_row[0]), str(repo_row[1])
    ws_rows = await pool.all(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id, CodeWorkspace.name, CodeWorkspace.is_base)
        .where(CodeWorkspace.code_repo_id == repo_id)
    )
    base_ws_id = next((int(r[0]) for r in ws_rows if r[2]), None)
    exact_row = next((r for r in ws_rows if str(r[1]) == workspace), None)
    if exact_row is None:
        if workspace != BASE_WORKSPACE and base_ws_id is not None:
            return ResolvedWorkspace(
                repo_id=repo_id,
                repo_key=repo_key,
                root_path=root_path,
                workspace=workspace,
                ws_id=base_ws_id,
                base_ws_id=base_ws_id,
                is_base=False,
                fallback_to_base=True,
                overlay_paths=frozenset(),
                tombstones=frozenset(),
            )
        return None
    ws_id, is_base = int(exact_row[0]), bool(exact_row[2])
    if is_base or base_ws_id is None or ws_id == base_ws_id:
        return ResolvedWorkspace(
            repo_id=repo_id,
            repo_key=repo_key,
            root_path=root_path,
            workspace=workspace,
            ws_id=ws_id,
            base_ws_id=base_ws_id,
            is_base=is_base,
            fallback_to_base=False,
            overlay_paths=frozenset(),
            tombstones=frozenset(),
        )
    ov_rows = await pool.all(
        select(GraphFile)
        .columns(GraphFile.file_path, GraphFile.is_tombstone)
        .where(GraphFile.code_workspace_id == ws_id)
    )
    return ResolvedWorkspace(
        repo_id=repo_id,
        repo_key=repo_key,
        root_path=root_path,
        workspace=workspace,
        ws_id=ws_id,
        base_ws_id=base_ws_id,
        is_base=False,
        fallback_to_base=False,
        overlay_paths=frozenset(str(r[0]) for r in ov_rows),
        tombstones=frozenset(str(r[0]) for r in ov_rows if r[1]),
    )


def effective_ws_ids(ws: ResolvedWorkspace) -> tuple[int, ...]:
    if ws.base_ws_id is not None and ws.base_ws_id != ws.ws_id:
        return (ws.base_ws_id, ws.ws_id)
    return (ws.ws_id,)


def is_masked_base_row(ws: ResolvedWorkspace, row_ws_id: int, file_path: str) -> bool:
    return ws.base_ws_id is not None and row_ws_id != ws.ws_id and file_path in ws.overlay_paths


async def load_effective_nodes(pool: Pool, ws: ResolvedWorkspace) -> dict[str, SymbolMatch]:
    nodes: dict[str, SymbolMatch] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolNode).columns(*_NODE_COLS).where(SymbolNode.code_workspace_id == wid)
        )
        for row in rows:
            if not is_masked_base_row(ws, wid, str(row[5])):
                sym = node_row_to_match(row)
                nodes[sym.symbol_key] = sym
    return nodes


async def load_effective_edges(
    pool: Pool,
    ws: ResolvedWorkspace,
) -> list[tuple[str, str, str, str, int, int, str]]:
    out: list[tuple[str, str, str, str, int, int, str]] = []
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolEdge)
            .columns(
                SymbolEdge.file_path,
                SymbolEdge.source_key,
                SymbolEdge.target_key,
                SymbolEdge.edge_kind_type_id,
                SymbolEdge.line,
                SymbolEdge.confidence,
                SymbolEdge.detail,
            )
            .where(SymbolEdge.code_workspace_id == wid)
        )
        for fp, src, tgt, ek_id, line, conf, detail in rows:
            fp_s = str(fp)
            if not is_masked_base_row(ws, wid, fp_s):
                out.append(
                    (
                        fp_s,
                        str(src),
                        str(tgt),
                        edge_kind_name(int(ek_id)),
                        int(line),
                        int(conf),
                        str(detail),
                    )
                )
    return out


async def _query_ws_nodes(
    pool: Pool,
    ws: ResolvedWorkspace,
    pred: BoolPredicate,
) -> dict[str, SymbolMatch]:
    by_key: dict[str, SymbolMatch] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolNode)
            .columns(*_NODE_COLS)
            .where((SymbolNode.code_workspace_id == wid) & pred)
        )
        for row in rows:
            if not is_masked_base_row(ws, wid, str(row[5])):
                sym = node_row_to_match(row)
                by_key[sym.symbol_key] = sym
    return by_key


async def fetch_nodes_by_keys(
    pool: Pool,
    ws: ResolvedWorkspace,
    keys: Sequence[str],
) -> dict[str, SymbolMatch]:
    if not keys:
        return {}
    return await _query_ws_nodes(pool, ws, SymbolNode.symbol_key.in_any(tuple(dict.fromkeys(keys))))


async def fetch_nodes_by_files(
    pool: Pool,
    ws: ResolvedWorkspace,
    file_paths: Sequence[str],
) -> dict[str, SymbolMatch]:
    if not file_paths:
        return {}
    return await _query_ws_nodes(
        pool, ws, SymbolNode.file_path.in_any(tuple(dict.fromkeys(file_paths)))
    )


async def _search_fts_ranked(
    pool: Pool,
    ws: ResolvedWorkspace,
    tokens: tuple[str, ...],
    pat: str,
) -> dict[str, tuple[SymbolMatch, float]]:
    tsq = to_tsquery(" | ".join(f"{t}:*" for t in tokens), config="simple")
    pred = (
        SymbolNode.search_tsv.ts_match(tsq)
        | SymbolNode.name.ilike(pat)
        | SymbolNode.qualified_name.ilike(pat)
        | SymbolNode.file_path.ilike(pat)
    )
    by_key: dict[str, tuple[SymbolMatch, float]] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(SymbolNode)
            .columns(*_NODE_COLS, ts_rank_cd(SymbolNode.search_tsv, tsq).alias("fts_rank"))
            .where((SymbolNode.code_workspace_id == wid) & pred)
        )
        for row in rows:
            if not is_masked_base_row(ws, wid, str(row[5])):
                sym = node_row_to_match(row)
                rank_val = row[14]
                by_key[sym.symbol_key] = (
                    sym,
                    float(rank_val) if isinstance(rank_val, (int, float)) else 0.0,
                )
    return by_key


async def search_symbols_in_ws(
    pool: Pool,
    ws: ResolvedWorkspace,
    query: str,
) -> list[SymbolMatch]:
    q = query.strip()
    if not q:
        return []
    pat = f"%{escape_like(q)}%"
    tokens = tokenize_search_query(q)
    if tokens:
        by_key = await _search_fts_ranked(pool, ws, tokens, pat)
    else:
        pred = (
            SymbolNode.name.ilike(pat)
            | SymbolNode.qualified_name.ilike(pat)
            | SymbolNode.file_path.ilike(pat)
        )
        by_key = {k: (sym, 0.0) for k, sym in (await _query_ws_nodes(pool, ws, pred)).items()}
    ranked = list(by_key.values())
    ranked.sort(
        key=lambda pair: symbol_sort_key(
            pair[0], focal_query=q, query_tokens=tokens, fts_rank=pair[1]
        )
    )
    return [sym for sym, _ in ranked]


async def search_symbols(
    pool: Pool,
    query: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[SymbolMatch], int]:
    q = query.strip()
    if not q:
        return [], 0
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return [], 0
    results = await search_symbols_in_ws(pool, ws, q)
    return results[offset : offset + limit], len(results)


async def lookup_symbol_candidates(
    pool: Pool,
    ws: ResolvedWorkspace,
    symbol: str,
) -> list[SymbolMatch]:
    q = symbol.strip()
    if not q:
        return []
    norm_fp = q.replace("\\", "/").removeprefix("./")
    exact_pred = (
        (SymbolNode.symbol_key == q)
        | (SymbolNode.symbol_key == f"file:{norm_fp}")
        | (SymbolNode.qualified_name == q)
        | (SymbolNode.name == q)
    )
    by_key = await _query_ws_nodes(pool, ws, exact_pred)
    if not by_key and ("." in q or "::" in q):
        by_key = await _query_ws_nodes(
            pool, ws, SymbolNode.qualified_name.ilike(f"%{escape_like(q)}")
        )
    results = list(by_key.values())
    results.sort(key=lambda s: symbol_sort_key(s, focal_query=q))
    return results


async def _count_ws_entities(pool: Pool, ws: ResolvedWorkspace) -> tuple[int, int, int]:
    has_overlay = ws.base_ws_id is not None and ws.base_ws_id != ws.ws_id
    ov_tuple = tuple(sorted(ws.overlay_paths))
    async with pool.pipeline() as pipe:
        h_f = pipe.add(
            select(GraphFile)
            .columns(count())
            .where((GraphFile.code_workspace_id == ws.ws_id) & GraphFile.is_tombstone.is_false())
        )
        h_n = pipe.add(
            select(SymbolNode).columns(count()).where(SymbolNode.code_workspace_id == ws.ws_id)
        )
        h_e = pipe.add(
            select(SymbolEdge).columns(count()).where(SymbolEdge.code_workspace_id == ws.ws_id)
        )
        if has_overlay and ws.base_ws_id is not None:
            bf_pred: BoolPredicate = GraphFile.code_workspace_id == ws.base_ws_id
            bn_pred: BoolPredicate = SymbolNode.code_workspace_id == ws.base_ws_id
            be_pred: BoolPredicate = SymbolEdge.code_workspace_id == ws.base_ws_id
            if ov_tuple:
                bf_pred = bf_pred & (~GraphFile.file_path.in_any(ov_tuple))
                bn_pred = bn_pred & (~SymbolNode.file_path.in_any(ov_tuple))
                be_pred = be_pred & (~SymbolEdge.file_path.in_any(ov_tuple))
            h_bf = pipe.add(select(GraphFile).columns(count()).where(bf_pred))
            h_bn = pipe.add(select(SymbolNode).columns(count()).where(bn_pred))
            h_be = pipe.add(select(SymbolEdge).columns(count()).where(be_pred))
        else:
            h_bf = h_bn = h_be = None
    files_n = int(h_f.one()[0]) + (int(h_bf.one()[0]) if h_bf is not None else 0)
    nodes_n = int(h_n.one()[0]) + (int(h_bn.one()[0]) if h_bn is not None else 0)
    edges_n = int(h_e.one()[0]) + (int(h_be.one()[0]) if h_be is not None else 0)
    return files_n, nodes_n, edges_n


async def codegraph_status(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> GraphStatus:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return GraphStatus(
            repo_key=repo_key,
            root_path="",
            workspace=workspace,
            is_base=workspace == BASE_WORKSPACE,
            indexed=False,
            file_count=0,
            node_count=0,
            edge_count=0,
        )
    file_count, node_count, edge_count = await _count_ws_entities(pool, ws)
    return GraphStatus(
        repo_key=repo_key,
        root_path=ws.root_path,
        workspace=workspace,
        is_base=ws.is_base,
        indexed=True,
        file_count=file_count,
        node_count=node_count,
        edge_count=edge_count,
        overlay_file_count=len(ws.overlay_paths),
        tombstone_count=len(ws.tombstones),
        fallback_to_base=ws.fallback_to_base,
    )
