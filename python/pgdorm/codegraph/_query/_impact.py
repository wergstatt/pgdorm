"""PG-native `WITH RECURSIVE` hub-damped impact analysis and hunk-scoped `find_affected`."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm.codegraph._query._models import (
    AffectedResult,
    ImpactResult,
    SymbolMatch,
    edge_kind_name,
    is_doc_path,
)
from pgdorm.codegraph._query._overlay import (
    ResolvedWorkspace,
    fetch_nodes_by_files,
    fetch_nodes_by_keys,
    lookup_symbol_candidates,
    resolve_workspace,
)
from pgdorm.codegraph._query._spans import (
    build_suggested_commands,
    is_dead_candidate,
    merge_file_specs,
    partition_impact_symbols,
    select_span_seeds,
)
from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
    EdgeKindType,
    NodeKindType,
    SymbolEdge,
    SymbolNode,
)
from pgdorm.model import BoolPredicate, func, lit
from pgdorm.query import Cte, CycleClause, count, cte, recursive_cte, select, with_
from pgdorm.runtime import Pool

_HUB_IN_DEGREE = 30
_IMPACT_EDGE_KINDS: tuple[EdgeKindType, ...] = (
    EdgeKindType.CALLS,
    EdgeKindType.EXTENDS,
    EdgeKindType.INSTANTIATES,
    EdgeKindType.REFERENCES,
    EdgeKindType.READS_TABLE,
    EdgeKindType.DOCUMENTS,
    EdgeKindType.WRITES_TABLE,
    EdgeKindType.READS_COLUMN,
    EdgeKindType.WRITES_COLUMN,
    EdgeKindType.FK_REFERENCES,
    EdgeKindType.REGISTERS_IN,
    EdgeKindType.EXECUTES_SQL_SHAPE,
)


def _edge_ws_pred(ws: ResolvedWorkspace) -> BoolPredicate:
    if ws.base_ws_id is not None and ws.base_ws_id != ws.ws_id:
        if ws.overlay_paths:
            ov = tuple(sorted(ws.overlay_paths))
            return (SymbolEdge.code_workspace_id == ws.ws_id) | (
                (SymbolEdge.code_workspace_id == ws.base_ws_id) & (~SymbolEdge.file_path.in_any(ov))
            )
        return SymbolEdge.code_workspace_id == ws.base_ws_id
    return SymbolEdge.code_workspace_id == ws.ws_id


def _build_eff_edges_cte(ws: ResolvedWorkspace) -> Cte:
    ws_pred = _edge_ws_pred(ws)
    direct = (
        select(SymbolEdge)
        .columns(
            SymbolEdge.source_key.alias("source_key"),
            SymbolEdge.target_key.alias("target_key"),
            SymbolEdge.edge_kind_type_id.alias("edge_kind_type_id"),
            SymbolEdge.line.alias("line"),
        )
        .where(ws_pred & SymbolEdge.edge_kind_type_id.in_any(_IMPACT_EDGE_KINDS))
    )
    col_to_tbl = (
        select(SymbolEdge)
        .columns(
            SymbolEdge.source_key.alias("source_key"),
            SymbolEdge.target_key.alias("target_key"),
            SymbolEdge.edge_kind_type_id.alias("edge_kind_type_id"),
            SymbolEdge.line.alias("line"),
        )
        .join(
            SymbolNode,
            on=(SymbolNode.code_workspace_id == SymbolEdge.code_workspace_id)
            & (SymbolNode.symbol_key == SymbolEdge.target_key),
        )
        .where(
            ws_pred
            & (SymbolEdge.edge_kind_type_id == EdgeKindType.CONTAINS)
            & (SymbolNode.node_kind_type_id == NodeKindType.PG_COLUMN)
        )
    )
    return cte("eff_edges", direct.union_all(col_to_tbl))


async def _find_hub_keys(
    pool: Pool,
    ws: ResolvedWorkspace,
    keys: Sequence[str],
) -> set[str]:
    eff_edges = _build_eff_edges_cte(ws)
    q = with_(
        eff_edges,
        query=select(eff_edges)
        .columns(eff_edges.col("target_key"))
        .where(eff_edges.col("target_key").in_any(tuple(dict.fromkeys(keys))))
        .group_by(eff_edges.col("target_key"))
        .having(count() >= lit(_HUB_IN_DEGREE)),
    )
    return {str(r[0]) for r in await pool.all(q)}


def _build_recursive_walk_query(
    ws: ResolvedWorkspace,
    expand_seeds: tuple[str, ...],
    max_depth: int,
) -> object:
    eff_edges = _build_eff_edges_cte(ws)
    in_deg = cte(
        "in_deg",
        select(SymbolEdge)
        .columns(SymbolEdge.target_key.alias("target_key"), count().alias("deg"))
        .where(_edge_ws_pred(ws) & SymbolEdge.edge_kind_type_id.in_any(_IMPACT_EDGE_KINDS))
        .group_by(SymbolEdge.target_key),
    )
    walk = recursive_cte(
        "walk",
        select(eff_edges)
        .columns(
            func("concat", eff_edges.col("source_key")).alias("node_key"),
            eff_edges.col("edge_kind_type_id").alias("edge_kind_type_id"),
            eff_edges.col("line").alias("line"),
            lit(1).alias("depth"),
        )
        .where(eff_edges.col("target_key").in_any(expand_seeds)),
        lambda r: (
            select(eff_edges)
            .columns(
                func("concat", eff_edges.col("source_key")).alias("node_key"),
                eff_edges.col("edge_kind_type_id").alias("edge_kind_type_id"),
                eff_edges.col("line").alias("line"),
                (r.col("depth", int) + lit(1)).alias("depth"),
            )
            .join(r, on=eff_edges.col("target_key") == r.col("node_key"))
            .join(in_deg, on=in_deg.col("target_key") == r.col("node_key"))
            .where(
                (r.col("depth", int) < lit(max_depth))
                & (in_deg.col("deg", int) < lit(_HUB_IN_DEGREE))
            )
        ),
        cycle=CycleClause(columns=("node_key",), set_col="is_cycle", using_col="path"),
    )
    return with_(
        eff_edges,
        in_deg,
        walk,
        query=select(walk)
        .columns(
            walk.col("node_key"),
            walk.col("edge_kind_type_id"),
            walk.col("line"),
            walk.col("depth"),
        )
        .where(walk.col("is_cycle").is_false())
        .order_by(walk.col("depth").asc(), walk.col("line").asc()),
    )


def _collect_reached_rows(
    rows: Sequence[tuple[object, ...]], seed_set: set[str]
) -> dict[str, tuple[int, int, int]]:
    reached: dict[str, tuple[int, int, int]] = {}
    for node_key, ek_id, line, depth in rows:
        nk = str(node_key)
        if nk in seed_set or nk in reached:
            continue
        reached[nk] = (
            ek_id if isinstance(ek_id, int) else 0,
            line if isinstance(line, int) else 0,
            depth if isinstance(depth, int) else 1,
        )
    return reached


async def _run_recursive_impact(
    pool: Pool,
    ws: ResolvedWorkspace,
    seed_keys: Sequence[str],
    *,
    max_depth: int,
    damp_focal_hubs: bool,
) -> tuple[list[SymbolMatch], tuple[str, ...]]:
    if max_depth <= 0 or not seed_keys:
        return [], ()
    damped_keys: set[str] = set()
    expand_seeds = tuple(dict.fromkeys(seed_keys))
    if damp_focal_hubs:
        damped_keys = await _find_hub_keys(pool, ws, expand_seeds)
        expand_seeds = tuple(k for k in expand_seeds if k not in damped_keys)
    reached: dict[str, tuple[int, int, int]] = {}
    if expand_seeds:
        q = _build_recursive_walk_query(ws, expand_seeds, max_depth)
        rows = await pool.all(q)  # ty: ignore[invalid-argument-type]
        reached = _collect_reached_rows(rows, set(seed_keys))
    if reached:
        damped_keys.update(await _find_hub_keys(pool, ws, tuple(reached)))
    hydrated = await fetch_nodes_by_keys(pool, ws, (*reached, *damped_keys))
    impacted = [
        replace(hydrated[nk], edge_kind=edge_kind_name(ek_id), line=ln, depth=dp)
        for nk, (ek_id, ln, dp) in reached.items()
        if nk in hydrated
    ]
    damped_names = tuple(sorted({hydrated[k].qualified_name for k in damped_keys if k in hydrated}))
    return impacted, damped_names


async def compute_impact(
    pool: Pool,
    symbol: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    max_depth: int = 4,
) -> ImpactResult:
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None:
        return ImpactResult(
            focal_symbols=(),
            impacted=(),
            python_files=(),
            unit_tests=(),
            integration_tests=(),
            affected_docs=(),
            max_depth=max_depth,
        )
    focal = await lookup_symbol_candidates(pool, ws, symbol)
    if not focal:
        return ImpactResult(
            focal_symbols=(),
            impacted=(),
            python_files=(),
            unit_tests=(),
            integration_tests=(),
            affected_docs=(),
            max_depth=max_depth,
        )
    impacted, hub_damped = await _run_recursive_impact(
        pool, ws, (focal[0].symbol_key,), max_depth=max_depth, damp_focal_hubs=False
    )
    py_files, unit_t, int_t, _, _, docs_t, docs, node_ids = partition_impact_symbols(impacted)
    return ImpactResult(
        focal_symbols=(focal[0],),
        impacted=tuple(impacted),
        python_files=py_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        affected_docs=docs,
        max_depth=max_depth,
        docs_tests=docs_t,
        hub_damped=hub_damped,
        test_node_ids=node_ids,
    )


def _select_seeds_for_spans(
    nodes: Mapping[str, SymbolMatch],
    spans: Sequence[object],
) -> tuple[list[str], list[SymbolMatch]]:
    by_file: dict[str, list[tuple[str, str, int, int]]] = {}
    for sym in nodes.values():
        by_file.setdefault(sym.file_path, []).append(
            (sym.symbol_key, sym.kind, sym.start_line, sym.end_line)
        )
    seed_keys: list[str] = []
    seen: set[str] = set()
    for span in spans:
        fp = getattr(span, "file_path", "")
        for key in select_span_seeds(by_file.get(fp, ()), span):  # ty: ignore[invalid-argument-type]
            if key not in seen:
                seen.add(key)
                seed_keys.append(key)
    changed_syms = [nodes[k] for k in seed_keys if k in nodes and nodes[k].kind != "FILE"]
    return seed_keys, changed_syms


async def _find_unreferenced_changed(
    pool: Pool,
    ws: ResolvedWorkspace,
    changed_syms: Sequence[SymbolMatch],
) -> tuple[SymbolMatch, ...]:
    cands = [s for s in changed_syms if is_dead_candidate(s)]
    if not cands:
        return ()
    cand_keys = tuple(s.symbol_key for s in cands)
    rows = await pool.all(
        select(SymbolEdge)
        .columns(SymbolEdge.target_key)
        .distinct()
        .where(
            _edge_ws_pred(ws)
            & SymbolEdge.edge_kind_type_id.in_any(_IMPACT_EDGE_KINDS)
            & SymbolEdge.target_key.in_any(cand_keys)
        )
    )
    referenced = {str(r[0]) for r in rows}
    return tuple(s for s in cands if s.symbol_key not in referenced)


async def find_affected(
    pool: Pool,
    files: Sequence[str],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    max_depth: int = 4,
    diff_range: str = "",
) -> AffectedResult:
    spans = merge_file_specs(files)
    changed_files = tuple(s.file_path for s in spans)
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None or not spans:
        return AffectedResult(
            changed_files=changed_files,
            python_files=(),
            unit_tests=(),
            integration_tests=(),
            affected_docs=(),
            max_depth=max_depth,
            diff_range=diff_range,
        )
    seed_nodes = await fetch_nodes_by_files(pool, ws, changed_files)
    seed_keys, changed_syms = _select_seeds_for_spans(seed_nodes, spans)
    unreferenced = await _find_unreferenced_changed(pool, ws, changed_syms)
    impacted, hub_damped = await _run_recursive_impact(
        pool, ws, seed_keys, max_depth=max_depth, damp_focal_hubs=len(seed_keys) > 1
    )
    live_files = {sym.file_path for sym in seed_nodes.values()}
    live_seed_files = tuple(fp for fp in changed_files if fp in live_files or is_doc_path(fp))
    py_files, unit_t, int_t, d_unit, d_int, docs_t, docs, node_ids = partition_impact_symbols(
        impacted, live_seed_files
    )
    cmds = build_suggested_commands(
        changed_files=live_seed_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        docs_tests=docs_t,
    )
    return AffectedResult(
        changed_files=changed_files,
        python_files=py_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        affected_docs=docs,
        max_depth=max_depth,
        docs_tests=docs_t,
        hub_damped=hub_damped,
        direct_unit_tests=d_unit,
        direct_integration_tests=d_int,
        changed_symbols=tuple(changed_syms),
        unreferenced_changed=unreferenced,
        suggested_commands=cmds,
        test_node_ids=node_ids,
        diff_range=diff_range,
    )
