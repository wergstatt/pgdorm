"""Shortest cross-layer dependency path tracing via bidirectional frontier BFS."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.codegraph._query._inspect import resolve_focal_symbols
from pgdorm.codegraph._query._overlay import (
    NODE_COLS,
    WorkspaceScope,
    build_overlay_bundle,
    resolve_workspace_scope,
    row_to_symbol_match,
)
from pgdorm.codegraph._query._types import (
    NEIGHBORHOOD_EDGE_IDS,
    SymbolMatch,
    edge_kind_name,
    is_test_path,
)
from pgdorm.codegraph._schema import EdgeKindType, GraphFile, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE
from pgdorm.query import (
    Cte,
    ResultRow,
    Select,
    SetOp,
    WithQuery,
    cte,
    lit,
    not_exists,
    select,
    union_all,
    with_,
)
from pgdorm.runtime import Pool

TraceDirection = Literal["both", "forward", "reverse"]

# Caps expanded nodes per BFS level after checking every returned edge for target hits.
MAX_TRACE_FRONTIER = 512


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceStep:
    """One hop along a shortest cross-layer dependency path."""

    symbol: SymbolMatch
    edge_kind: str
    line: int
    depth: int


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceResult:
    """Shortest path result between two symbols across Python, PyO3 FFI, Rust, and docs."""

    source: SymbolMatch | None
    target: SymbolMatch | None
    steps: tuple[TraceStep, ...]
    found: bool
    max_depth: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _HopSpec:
    """Parameters for one level-synchronous frontier expansion query."""

    frontier: tuple[str, ...]
    fwd_ids: tuple[EdgeKindType, ...]
    rev_ids: tuple[EdgeKindType, ...]
    include_tests: bool


def _direction_edge_ids(
    direction: TraceDirection,
    *,
    expand_fwd: bool,
) -> tuple[tuple[EdgeKindType, ...], tuple[EdgeKindType, ...]]:
    ffi_only = (EdgeKindType.FFI_BINDS,)
    if direction == "both":
        return NEIGHBORHOOD_EDGE_IDS, NEIGHBORHOOD_EDGE_IDS
    want_forward = (direction == "forward") == expand_fwd
    return (NEIGHBORHOOD_EDGE_IDS, ffi_only) if want_forward else (ffi_only, NEIGHBORHOOD_EDGE_IDS)


def _edge_branch(
    ws_id: int,
    spec: _HopSpec,
    *,
    forward: bool,
    overridden: Cte | None = None,
) -> Select[ResultRow]:
    from_col = SymbolEdge.source_key if forward else SymbolEdge.target_key
    to_col = SymbolEdge.target_key if forward else SymbolEdge.source_key
    edge_ids = spec.fwd_ids if forward else spec.rev_ids
    pred = (
        (SymbolEdge.code_workspace_id == ws_id)
        & from_col.in_any(spec.frontier)
        & SymbolEdge.edge_kind_type_id.in_any(edge_ids)
    )
    if not spec.include_tests:
        fp = SymbolEdge.file_path
        pred = pred & ~(fp.ilike("tests/%") | fp.ilike("%/test_%.py"))
    if overridden is not None:
        pred = pred & not_exists(
            select(overridden)
            .columns(lit(1))
            .where(overridden[GraphFile.file_path] == SymbolEdge.file_path)
        )
    return (
        select(SymbolEdge)
        .columns(
            from_col.alias("from_key"),
            to_col.alias("to_key"),
            SymbolEdge.edge_kind_type_id.alias("edge_kind_type_id"),
            SymbolEdge.line.alias("line"),
        )
        .where(pred)
    )


def _build_hop_query(
    scope: WorkspaceScope,
    spec: _HopSpec,
) -> SetOp[ResultRow] | WithQuery[ResultRow]:
    if not scope.is_overlay:
        fwd = _edge_branch(scope.ws_id, spec, forward=True)
        rev = _edge_branch(scope.ws_id, spec, forward=False)
        return union_all(fwd, rev)
    assert scope.base_ws_id is not None
    overridden = cte(
        "overridden_files",
        select(GraphFile)
        .columns(GraphFile.file_path)
        .where(GraphFile.code_workspace_id == scope.ws_id),
        materialized=True,
    )
    ws_fwd = _edge_branch(scope.ws_id, spec, forward=True)
    base_fwd = _edge_branch(scope.base_ws_id, spec, forward=True, overridden=overridden)
    ws_rev = _edge_branch(scope.ws_id, spec, forward=False)
    base_rev = _edge_branch(scope.base_ws_id, spec, forward=False, overridden=overridden)
    return with_(
        overridden,
        query=union_all(union_all(ws_fwd, base_fwd), union_all(ws_rev, base_rev)),
    )


def _dedupe_hop_edges(rows: Sequence[tuple[object, ...]]) -> list[tuple[str, str, str, int]]:
    edges: dict[tuple[str, str, str], int] = {}
    for row in rows:
        key = (str(row[0]), str(row[1]), edge_kind_name(int(str(row[2]))))
        line = int(str(row[3]))
        edges[key] = min(line, edges.setdefault(key, line))
    return sorted((fk, tk, ek, ln) for (fk, tk, ek), ln in edges.items())


def _advance_frontier(
    edges: list[tuple[str, str, str, int]],
    own_parent: dict[str, tuple[str, str, int] | None],
    other_parent: dict[str, tuple[str, str, int] | None],
    *,
    max_frontier: int = MAX_TRACE_FRONTIER,
) -> tuple[str | None, tuple[str, ...]]:
    next_nodes: set[str] = set()
    hits: list[str] = []
    for from_key, to_key, ek, line in edges:
        if to_key in own_parent:
            continue
        own_parent[to_key] = (from_key, ek, line)
        if to_key in other_parent:
            hits.append(to_key)
        else:
            next_nodes.add(to_key)
    if hits:
        return min(hits), ()
    return None, tuple(sorted(next_nodes)[:max_frontier])


def _reconstruct_meeting_path(
    meet: str,
    fwd_parent: dict[str, tuple[str, str, int] | None],
    rev_parent: dict[str, tuple[str, str, int] | None],
) -> list[tuple[str, str, int]]:
    path: list[tuple[str, str, int]] = []
    node = meet
    while (link := fwd_parent[node]) is not None:
        prev_node, ek, line = link
        path.append((node, ek, line))
        node = prev_node
    path.append((node, "", 0))
    path.reverse()
    node = meet
    while (link := rev_parent[node]) is not None:
        next_node, ek, line = link
        path.append((next_node, ek, line))
        node = next_node
    return path


async def _search_shortest_path(
    pool: Pool,
    scope: WorkspaceScope,
    src_keys: frozenset[str],
    tgt_keys: frozenset[str],
    *,
    direction: TraceDirection,
    max_depth: int,
    include_tests: bool,
) -> list[tuple[str, str, int]]:
    fwd_frontier = tuple(sorted(src_keys))
    rev_frontier = tuple(sorted(tgt_keys))
    fwd_parent: dict[str, tuple[str, str, int] | None] = dict.fromkeys(fwd_frontier)
    rev_parent: dict[str, tuple[str, str, int] | None] = dict.fromkeys(rev_frontier)

    for _ in range(max_depth):
        if not fwd_frontier or not rev_frontier:
            return []
        expand_fwd = len(fwd_frontier) <= len(rev_frontier)
        frontier = fwd_frontier if expand_fwd else rev_frontier
        fwd_ids, rev_ids = _direction_edge_ids(direction, expand_fwd=expand_fwd)
        rows = await pool.all(
            _build_hop_query(
                scope,
                _HopSpec(
                    frontier=frontier,
                    fwd_ids=fwd_ids,
                    rev_ids=rev_ids,
                    include_tests=include_tests,
                ),
            )
        )
        edges = _dedupe_hop_edges(rows)
        if expand_fwd:
            meet, fwd_frontier = _advance_frontier(edges, fwd_parent, rev_parent)
        else:
            meet, rev_frontier = _advance_frontier(edges, rev_parent, fwd_parent)
        if meet is not None:
            return _reconstruct_meeting_path(meet, fwd_parent, rev_parent)
    return []


async def _hydrate_symbols(
    pool: Pool,
    scope: WorkspaceScope,
    keys: tuple[str, ...],
) -> dict[str, SymbolMatch]:
    bundle = build_overlay_bundle(scope)
    nodes = bundle.nodes
    node_exprs = tuple(nodes[col] for col in NODE_COLS)
    rows = await pool.all(
        with_(
            nodes,
            query=(
                select(nodes).columns(*node_exprs).where(nodes[SymbolNode.symbol_key].in_any(keys))
            ),
        )
    )
    return {m.symbol_key: m for m in (row_to_symbol_match(r) for r in rows)}


def _assemble_steps(
    raw_path: list[tuple[str, str, int]],
    hydrated: dict[str, SymbolMatch],
    *,
    include_tests: bool,
) -> tuple[TraceStep, ...]:
    steps: list[TraceStep] = []
    for depth, (sym_key, ek, line) in enumerate(raw_path):
        sym = hydrated.get(sym_key)
        if sym is None:
            continue
        if not include_tests and is_test_path(sym.file_path):
            return ()
        steps.append(TraceStep(symbol=sym, edge_kind=ek, line=line, depth=depth))
    return tuple(steps)


def _trace_miss(src: SymbolMatch | None, tgt: SymbolMatch | None, max_depth: int) -> TraceResult:
    return TraceResult(source=src, target=tgt, steps=(), found=False, max_depth=max_depth)


def _trivial_trace(
    sources: list[SymbolMatch],
    targets: list[SymbolMatch],
    max_depth: int,
) -> TraceResult | None:
    src_match = sources[0] if sources else None
    tgt_match = targets[0] if targets else None
    if not sources or not targets:
        return _trace_miss(src_match, tgt_match, max_depth)
    src_keys = frozenset(s.symbol_key for s in sources)
    tgt_keys = frozenset(t.symbol_key for t in targets)
    overlap = sorted(src_keys & tgt_keys)
    if overlap:
        same_sym = next(s for s in sources if s.symbol_key == overlap[0])
        return TraceResult(
            source=same_sym,
            target=same_sym,
            steps=(TraceStep(symbol=same_sym, edge_kind="", line=0, depth=0),),
            found=True,
            max_depth=max_depth,
        )
    if max_depth <= 0:
        return _trace_miss(src_match, tgt_match, max_depth)
    return None


async def trace_path(
    pool: Pool,
    source: str,
    target: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    direction: TraceDirection = "both",
    max_depth: int = 6,
    include_tests: bool = False,
) -> TraceResult:
    """Find the shortest dependency path between `source` and `target` via bounded BFS."""
    if direction not in ("both", "forward", "reverse"):
        raise ValueError(
            f"Invalid direction {direction!r}; expected 'both', 'forward', or 'reverse'."
        )
    scope = await resolve_workspace_scope(pool, repo_key=repo_key, workspace=workspace)
    if scope is None:
        return _trace_miss(None, None, max_depth)
    sources = await resolve_focal_symbols(pool, scope, source)
    targets = await resolve_focal_symbols(pool, scope, target)
    early = _trivial_trace(sources, targets, max_depth)
    if early is not None:
        return early
    src_keys = frozenset(s.symbol_key for s in sources)
    tgt_keys = frozenset(t.symbol_key for t in targets)
    raw_path = await _search_shortest_path(
        pool,
        scope,
        src_keys,
        tgt_keys,
        direction=direction,
        max_depth=max_depth,
        include_tests=include_tests,
    )
    hydrated = (
        await _hydrate_symbols(pool, scope, tuple(step[0] for step in raw_path)) if raw_path else {}
    )
    steps = _assemble_steps(raw_path, hydrated, include_tests=include_tests) if raw_path else ()
    if not steps:
        return _trace_miss(sources[0], targets[0], max_depth)
    return TraceResult(
        source=steps[0].symbol,
        target=steps[-1].symbol,
        steps=steps,
        found=True,
        max_depth=max_depth,
    )
