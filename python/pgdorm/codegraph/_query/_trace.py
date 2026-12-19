"""Shortest cross-layer dependency path tracing via 1-RTT recursive CTE."""

from collections import defaultdict, deque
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
from pgdorm.codegraph._schema import EdgeKindType, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE
from pgdorm.query import (
    Cte,
    ResultRow,
    Select,
    WithQuery,
    cte,
    lit,
    recursive_cte,
    select,
    union_all,
    with_,
)
from pgdorm.runtime import Pool

TraceDirection = Literal["both", "forward", "reverse"]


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


def _dir_edge_select(
    edges: Cte,
    *,
    forward: bool,
    edge_ids: tuple[EdgeKindType, ...],
    include_tests: bool,
) -> Select[ResultRow]:
    from_col = SymbolEdge.source_key if forward else SymbolEdge.target_key
    to_col = SymbolEdge.target_key if forward else SymbolEdge.source_key
    pred = edges[SymbolEdge.edge_kind_type_id].in_any(edge_ids)
    if not include_tests:
        fp = edges[SymbolEdge.file_path]
        pred = pred & ~(fp.ilike("tests/%") | fp.ilike("%/test_%.py"))
    return (
        select(edges)
        .columns(
            edges[from_col].alias("from_key"),
            edges[to_col].alias("to_key"),
            edges[SymbolEdge.edge_kind_type_id].alias("edge_kind_type_id"),
            edges[SymbolEdge.line].alias("line"),
        )
        .where(pred)
    )


def _direction_edge_ids(
    direction: TraceDirection,
) -> tuple[tuple[EdgeKindType, ...], tuple[EdgeKindType, ...]]:
    ffi_only = (EdgeKindType.FFI_BINDS,)
    if direction == "forward":
        return NEIGHBORHOOD_EDGE_IDS, ffi_only
    if direction == "reverse":
        return ffi_only, NEIGHBORHOOD_EDGE_IDS
    return NEIGHBORHOOD_EDGE_IDS, NEIGHBORHOOD_EDGE_IDS


def _build_trace_query(
    scope: WorkspaceScope,
    source_keys: tuple[str, ...],
    *,
    direction: TraceDirection,
    max_depth: int,
    include_tests: bool,
) -> WithQuery[ResultRow]:
    bundle = build_overlay_bundle(scope)
    fwd_ids, rev_ids = _direction_edge_ids(direction)
    fwd = _dir_edge_select(
        bundle.edges, forward=True, edge_ids=fwd_ids, include_tests=include_tests
    )
    rev = _dir_edge_select(
        bundle.edges, forward=False, edge_ids=rev_ids, include_tests=include_tests
    )
    prop_edges = cte("trace_edges", union_all(fwd, rev), materialized=True)

    from_col = lit("", pg_type="text").alias("from_key")
    to_col = lit("", pg_type="text").alias("to_key")
    prev_col = lit("", pg_type="text").alias("prev_key")
    node_col = lit("", pg_type="text").alias("node_key")
    ek_col = lit(0, pg_type="int4").alias("edge_kind_type_id")
    line_col = lit(0, pg_type="int4").alias("line")
    depth_col = lit(1, pg_type="int4").alias("depth")

    walk = recursive_cte(
        "trace_walk",
        base=(
            select(prop_edges)
            .columns(
                prop_edges[from_col].alias("prev_key"),
                prop_edges[to_col].alias("node_key"),
                prop_edges[ek_col].alias("edge_kind_type_id"),
                prop_edges[line_col].alias("line"),
                depth_col,
            )
            .where(prop_edges[from_col].in_any(source_keys))
        ),
        step=lambda self_ref: (
            select(prop_edges)
            .join_cte(self_ref, prop_edges[from_col], self_ref[node_col])
            .columns(
                prop_edges[from_col].alias("prev_key"),
                prop_edges[to_col].alias("node_key"),
                prop_edges[ek_col].alias("edge_kind_type_id"),
                prop_edges[line_col].alias("line"),
                (self_ref[depth_col] + 1).alias("depth"),
            )
            .where(self_ref[depth_col] < max_depth)
        ),
        columns=("prev_key", "node_key", "edge_kind_type_id", "line", "depth"),
        cycle=(("node_key",), "is_cycle", "path"),
    )

    return with_(
        prop_edges,
        walk,
        query=(
            select(walk)
            .columns(walk[prev_col], walk[node_col], walk[ek_col], walk[line_col], walk[depth_col])
            .where(~walk.cycle_flag)
        ),
    )


def _build_adjacency(rows: Sequence[tuple[object, ...]]) -> dict[str, list[tuple[str, str, int]]]:
    adj: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    seen_edges: set[tuple[str, str, str]] = set()
    for row in rows:
        prev_key = str(row[0])
        node_key = str(row[1])
        ek = edge_kind_name(int(str(row[2])))
        line = int(str(row[3]))
        edge_id = (prev_key, node_key, ek)
        if edge_id in seen_edges:
            continue
        seen_edges.add(edge_id)
        adj[prev_key].append((node_key, ek, line))
    for edges in adj.values():
        edges.sort()
    return adj


def _reconstruct_shortest_path(
    rows: Sequence[tuple[object, ...]],
    source_keys: frozenset[str],
    target_keys: frozenset[str],
) -> list[tuple[str, str, int]]:
    adj = _build_adjacency(rows)
    queue: deque[str] = deque(sorted(source_keys))
    parent: dict[str, tuple[str, str, int] | None] = dict.fromkeys(queue)
    hit: str | None = None
    while queue:
        cur = queue.popleft()
        if cur in target_keys:
            hit = cur
            break
        for nxt, ek, line in adj.get(cur, ()):
            if nxt in parent:
                continue
            parent[nxt] = (cur, ek, line)
            queue.append(nxt)
    if hit is None:
        return []
    path: list[tuple[str, str, int]] = []
    node: str = hit
    while True:
        link = parent[node]
        if link is None:
            path.append((node, "", 0))
            break
        prev_node, ek, line = link
        path.append((node, ek, line))
        node = prev_node
    path.reverse()
    return path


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
    """Find the shortest dependency path between `source` and `target` in one CTE walk."""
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
    rows = await pool.all(
        _build_trace_query(
            scope,
            tuple(sorted(src_keys)),
            direction=direction,
            max_depth=max_depth,
            include_tests=include_tests,
        )
    )
    raw_path = _reconstruct_shortest_path(rows, src_keys, tgt_keys)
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
