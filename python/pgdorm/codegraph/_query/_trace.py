"""Bidirectional shortest-path trace reconstruction and live DB trace execution."""

from collections.abc import Mapping, Sequence

from pgdorm.codegraph._query._overlay import (
    load_effective_edges,
    load_effective_nodes,
    lookup_symbol_candidates,
    resolve_workspace,
)
from pgdorm.codegraph._query._types import (
    SymbolMatch,
    TraceOptions,
    TraceResult,
    TraceStep,
    WorkspaceScope,
    edge_kind_name,
    is_test_path,
)
from pgdorm.runtime import Pool

_DEFAULT_MAX_FRONTIER = 250
_SKIP_TRACE_EDGES: frozenset[str] = frozenset(
    {"CONTAINS", "IMPORTS", "TYPE_ONLY_IMPORT", "WITHIN_CONTEXT", "USES_ESCAPE_HATCH"}
)


def _dedupe_hop_edges(
    rows: Sequence[tuple[str, str, int, int]],
) -> list[tuple[str, str, str, int]]:
    out: list[tuple[str, str, str, int]] = []
    seen: set[tuple[str, str, str]] = set()
    for src, tgt, ek_id, line in rows:
        ek_name = edge_kind_name(ek_id)
        key = (src, tgt, ek_name)
        if key not in seen:
            seen.add(key)
            out.append((src, tgt, ek_name, line))
    return out


def _advance_frontier(
    edges: Sequence[tuple[str, str, str, int]],
    own_parent: dict[str, tuple[str, str, int] | None],
    other_parent: Mapping[str, tuple[str, str, int] | None],
    *,
    max_frontier: int = _DEFAULT_MAX_FRONTIER,
) -> tuple[str | None, tuple[str, ...]]:
    next_keys: list[str] = []
    for src, tgt, ek_name, line in edges:
        if tgt in own_parent:
            continue
        own_parent[tgt] = (src, ek_name, line)
        if tgt in other_parent:
            return tgt, ()
        if len(next_keys) < max_frontier:
            next_keys.append(tgt)
    return None, tuple(next_keys)


def _reconstruct_meeting_path(
    meeting_key: str,
    fwd_parent: Mapping[str, tuple[str, str, int] | None],
    rev_parent: Mapping[str, tuple[str, str, int] | None],
) -> list[tuple[str, str, int]]:
    left: list[tuple[str, str, int]] = []
    cur = meeting_key
    while True:
        parent = fwd_parent.get(cur)
        if parent is None:
            left.append((cur, "", 0))
            break
        prev_key, ek_name, line = parent
        left.append((cur, ek_name, line))
        cur = prev_key
    left.reverse()

    right: list[tuple[str, str, int]] = []
    cur = meeting_key
    while True:
        nxt = rev_parent.get(cur)
        if nxt is None:
            break
        next_key, ek_name, line = nxt
        right.append((next_key, ek_name, line))
        cur = next_key
    return [*left, *right]


def _assemble_steps(
    raw_path: Sequence[tuple[str, str, int]],
    hydrated: Mapping[str, SymbolMatch],
    *,
    include_tests: bool,
) -> tuple[TraceStep, ...]:
    steps: list[TraceStep] = []
    for sym_key, ek_name, line in raw_path:
        sym = hydrated.get(sym_key)
        if sym is None:
            continue
        if not include_tests and is_test_path(sym.file_path):
            return ()
        steps.append(TraceStep(symbol=sym, edge_kind=ek_name, line=line, depth=len(steps)))
    return tuple(steps)


def _build_trace_adj(
    edges: Sequence[tuple[str, str, str, str, int, int, str]],
    nodes: Mapping[str, SymbolMatch],
    *,
    direction: str,
    include_tests: bool,
) -> tuple[dict[str, list[tuple[str, str, int]]], dict[str, list[tuple[str, str, int]]]]:
    fwd: dict[str, list[tuple[str, str, int]]] = {}
    rev: dict[str, list[tuple[str, str, int]]] = {}

    def _allowed(key: str) -> bool:
        if include_tests:
            return True
        sym = nodes.get(key)
        return sym is None or not is_test_path(sym.file_path)

    for _, src, tgt, ek, line, _, _ in edges:
        if ek in _SKIP_TRACE_EDGES or not (_allowed(src) and _allowed(tgt)):
            continue
        if direction in ("forward", "both") or ek == "FFI_BINDS":
            fwd.setdefault(src, []).append((tgt, ek, line))
            rev.setdefault(tgt, []).append((src, ek, line))
        if direction in ("reverse", "both") or ek == "FFI_BINDS":
            fwd.setdefault(tgt, []).append((src, ek, line))
            rev.setdefault(src, []).append((tgt, ek, line))
    return fwd, rev


def _run_bidir_bfs(
    src_key: str,
    tgt_key: str,
    fwd_adj: Mapping[str, list[tuple[str, str, int]]],
    rev_adj: Mapping[str, list[tuple[str, str, int]]],
    max_depth: int,
) -> list[tuple[str, str, int]] | None:
    fwd_parent: dict[str, tuple[str, str, int] | None] = {src_key: None}
    rev_parent: dict[str, tuple[str, str, int] | None] = {tgt_key: None}
    fwd_q: tuple[str, ...] = (src_key,)
    rev_q: tuple[str, ...] = (tgt_key,)
    for _ in range(max_depth):
        if not fwd_q or not rev_q:
            return None
        if len(fwd_q) <= len(rev_q):
            hop = [(u, v, ek, ln) for u in fwd_q for v, ek, ln in fwd_adj.get(u, ())]
            hit, fwd_q = _advance_frontier(hop, fwd_parent, rev_parent)
        else:
            hop = [(u, v, ek, ln) for u in rev_q for v, ek, ln in rev_adj.get(u, ())]
            hit, rev_q = _advance_frontier(hop, rev_parent, fwd_parent)
        if hit is not None:
            return _reconstruct_meeting_path(hit, fwd_parent, rev_parent)
    return None


async def trace_path(
    pool: Pool,
    source: str,
    target: str,
    *,
    scope: WorkspaceScope,
    options: TraceOptions | None = None,
) -> TraceResult:
    opts = options or TraceOptions()
    if opts.direction not in ("forward", "reverse", "both"):
        raise ValueError(
            f"Invalid direction {opts.direction!r}; expected forward, reverse, or both"
        )
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return TraceResult(
            source=None, target=None, steps=(), found=False, max_depth=opts.max_depth
        )
    src_cands = await lookup_symbol_candidates(pool, ws, source)
    tgt_cands = await lookup_symbol_candidates(pool, ws, target)
    src_sym = src_cands[0] if src_cands else None
    tgt_sym = tgt_cands[0] if tgt_cands else None
    if src_sym is not None and tgt_sym is not None and src_sym.symbol_key == tgt_sym.symbol_key:
        step = TraceStep(symbol=src_sym, edge_kind="", line=0, depth=0)
        return TraceResult(
            source=src_sym, target=tgt_sym, steps=(step,), found=True, max_depth=opts.max_depth
        )
    blocked = (
        src_sym is None
        or tgt_sym is None
        or opts.max_depth <= 0
        or (
            not opts.include_tests
            and (is_test_path(src_sym.file_path) or is_test_path(tgt_sym.file_path))
        )
    )
    if blocked:
        return TraceResult(
            source=src_sym, target=tgt_sym, steps=(), found=False, max_depth=opts.max_depth
        )
    assert src_sym is not None and tgt_sym is not None
    nodes = await load_effective_nodes(pool, ws)
    edges = await load_effective_edges(pool, ws)
    fwd_adj, rev_adj = _build_trace_adj(
        edges, nodes, direction=opts.direction, include_tests=opts.include_tests
    )
    raw_path = _run_bidir_bfs(
        src_sym.symbol_key, tgt_sym.symbol_key, fwd_adj, rev_adj, opts.max_depth
    )
    steps = (
        _assemble_steps(raw_path, nodes, include_tests=opts.include_tests)
        if raw_path is not None
        else ()
    )
    return TraceResult(
        source=src_sym,
        target=tgt_sym,
        steps=steps,
        found=bool(steps),
        max_depth=opts.max_depth,
    )
