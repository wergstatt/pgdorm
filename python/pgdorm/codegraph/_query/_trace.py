"""Shortest cross-layer dependency path tracing via bidirectional frontier BFS."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.codegraph._query._inspect import resolve_focal_symbols
from pgdorm.codegraph._query._overlay import (
    EdgeHopSpec,
    ResolvedWorkspace,
    build_edge_hop_query,
    hydrate_symbols,
    resolve_workspace_scope,
)
from pgdorm.codegraph._query._types import (
    NEIGHBORHOOD_EDGE_IDS,
    SymbolMatch,
    edge_kind_name,
    is_test_path,
)
from pgdorm.codegraph._schema import EdgeKindType
from pgdorm.codegraph._sync import WorkspaceScope
from pgdorm.runtime import Pool

TraceDirection = Literal["both", "forward", "reverse"]

# Caps expanded nodes per BFS level after checking every returned edge for target hits.
MAX_TRACE_FRONTIER = 512


@dataclass(frozen=True, kw_only=True, slots=True)
class TraceOptions:
    """Traversal direction, depth bound, and test inclusion for `trace_path`."""

    direction: TraceDirection = "both"
    max_depth: int = 6
    include_tests: bool = False


_DEFAULT_TRACE_OPTIONS = TraceOptions()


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
    resolved: ResolvedWorkspace,
    src_keys: frozenset[str],
    tgt_keys: frozenset[str],
    *,
    options: TraceOptions,
) -> list[tuple[str, str, int]]:
    fwd_frontier = tuple(sorted(src_keys))
    rev_frontier = tuple(sorted(tgt_keys))
    fwd_parent: dict[str, tuple[str, str, int] | None] = dict.fromkeys(fwd_frontier)
    rev_parent: dict[str, tuple[str, str, int] | None] = dict.fromkeys(rev_frontier)

    for _ in range(options.max_depth):
        if not fwd_frontier or not rev_frontier:
            return []
        expand_fwd = len(fwd_frontier) <= len(rev_frontier)
        frontier = fwd_frontier if expand_fwd else rev_frontier
        fwd_ids, rev_ids = _direction_edge_ids(options.direction, expand_fwd=expand_fwd)
        rows = await pool.all(
            build_edge_hop_query(
                resolved,
                EdgeHopSpec(
                    frontier=frontier,
                    fwd_ids=fwd_ids,
                    rev_ids=rev_ids,
                    include_tests=options.include_tests,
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
    scope: WorkspaceScope,
    options: TraceOptions = _DEFAULT_TRACE_OPTIONS,
) -> TraceResult:
    """Find the shortest dependency path between `source` and `target` via bounded BFS."""
    if options.direction not in ("both", "forward", "reverse"):
        raise ValueError(
            f"Invalid direction {options.direction!r}; expected 'both', 'forward', or 'reverse'."
        )
    resolved = await resolve_workspace_scope(pool, scope)
    if resolved is None:
        return _trace_miss(None, None, options.max_depth)
    sources = await resolve_focal_symbols(pool, resolved, source)
    targets = await resolve_focal_symbols(pool, resolved, target)
    early = _trivial_trace(sources, targets, options.max_depth)
    if early is not None:
        return early
    src_keys = frozenset(s.symbol_key for s in sources)
    tgt_keys = frozenset(t.symbol_key for t in targets)
    raw_path = await _search_shortest_path(pool, resolved, src_keys, tgt_keys, options=options)
    hydrated = (
        await hydrate_symbols(pool, resolved, tuple(step[0] for step in raw_path))
        if raw_path
        else {}
    )
    steps = (
        _assemble_steps(raw_path, hydrated, include_tests=options.include_tests) if raw_path else ()
    )
    if not steps:
        return _trace_miss(sources[0], targets[0], options.max_depth)
    return TraceResult(
        source=steps[0].symbol,
        target=steps[-1].symbol,
        steps=steps,
        found=True,
        max_depth=options.max_depth,
    )
