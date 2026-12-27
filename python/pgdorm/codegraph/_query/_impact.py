"""Hub-damped reverse impact analysis, hunk-scoped `find_affected`, and inner-loop hints."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm.codegraph._query._overlay import (
    load_effective_edges,
    load_effective_nodes,
    lookup_symbol_candidates,
    resolve_workspace,
)
from pgdorm.codegraph._query._spans import merge_file_specs, select_span_seeds
from pgdorm.codegraph._query._types import (
    AffectedResult,
    ImpactResult,
    SymbolMatch,
    extract_rust_crate,
    is_doc_path,
    is_integration_test_path,
    is_test_path,
    is_unit_test_path,
)
from pgdorm.codegraph._schema import BASE_WORKSPACE
from pgdorm.runtime import Pool

_DEAD_ELIGIBLE_KINDS: frozenset[str] = frozenset({"FUNCTION", "METHOD"})
_HUB_IN_DEGREE = 30
_SKIP_IMPACT_EDGES: frozenset[str] = frozenset(
    {"CONTAINS", "IMPORTS", "TYPE_ONLY_IMPORT", "WITHIN_CONTEXT", "USES_ESCAPE_HATCH"}
)


def _record_path_depth(depths: dict[str, int], path: str, depth: int) -> None:
    prev = depths.get(path)
    if prev is None or depth < prev:
        depths[path] = depth


def _is_dead_candidate(sym: SymbolMatch) -> bool:
    if sym.is_exported or sym.kind not in _DEAD_ELIGIBLE_KINDS:
        return False
    if is_test_path(sym.file_path) or is_doc_path(sym.file_path):
        return False
    if sym.name.startswith("__") and sym.name.endswith("__"):
        return False
    return not (sym.language == "RUST" and sym.kind == "METHOD" and not sym.name.startswith("_"))


def _build_suggested_commands(
    *,
    changed_files: Sequence[str],
    rust_crates: Sequence[str],
    ffi_hops: Sequence[SymbolMatch],
    unit_tests: Sequence[str],
    integration_tests: Sequence[str],
) -> tuple[str, ...]:
    cmds: list[str] = []
    for crate in rust_crates:
        if crate != "pgdorm-py":
            cmds.append(f"cargo test -p {crate}")
    if ffi_hops or "pgdorm-py" in rust_crates:
        cmds.append('PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop')
    if unit_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(unit_tests[:8])}")
    if integration_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(integration_tests[:5])}")
    py_changed = [p for p in changed_files if p.endswith((".py", ".pyi"))]
    if py_changed:
        cmds.append(f"uv run --no-sync ruff check {' '.join(py_changed[:8])}")
    return tuple(cmds)


def _build_reverse_adj(
    edges: Sequence[tuple[str, str, str, str, int, int, str]],
) -> dict[str, list[tuple[str, str, int]]]:
    rev: dict[str, list[tuple[str, str, int]]] = {}
    for _, src, tgt, ek, line, _, _ in edges:
        if ek in _SKIP_IMPACT_EDGES:
            continue
        rev.setdefault(tgt, []).append((src, ek, line))
        if ek == "FFI_BINDS":
            rev.setdefault(src, []).append((tgt, ek, line))
    return rev


def _record_damped(sym: SymbolMatch | None, seen_damped: set[str], damped: list[str]) -> None:
    if sym is not None and sym.qualified_name not in seen_damped:
        seen_damped.add(sym.qualified_name)
        damped.append(sym.qualified_name)


def _expand_reverse_node(
    cur: str,
    *,
    depth: int,
    nodes: Mapping[str, SymbolMatch],
    rev_adj: Mapping[str, list[tuple[str, str, int]]],
    visited: set[str],
    impacted: list[SymbolMatch],
    seen_damped: set[str],
    damped: list[str],
) -> list[str]:
    next_keys: list[str] = []
    for caller_key, ek, line in rev_adj.get(cur, ()):
        if caller_key in visited:
            continue
        visited.add(caller_key)
        sym = nodes.get(caller_key)
        if sym is not None:
            impacted.append(replace(sym, edge_kind=ek, line=line, depth=depth))
            if len(rev_adj.get(caller_key, ())) >= _HUB_IN_DEGREE:
                _record_damped(sym, seen_damped, damped)
                continue
        next_keys.append(caller_key)
    return next_keys


def _bfs_reverse(
    seed_keys: Sequence[str],
    nodes: Mapping[str, SymbolMatch],
    rev_adj: Mapping[str, list[tuple[str, str, int]]],
    *,
    max_depth: int,
    damp_focal_hubs: bool,
) -> tuple[list[SymbolMatch], tuple[str, ...]]:
    if max_depth <= 0 or not seed_keys:
        return [], ()
    visited: set[str] = set(seed_keys)
    frontier: list[str] = list(seed_keys)
    impacted: list[SymbolMatch] = []
    damped: list[str] = []
    seen_damped: set[str] = set()

    for depth in range(1, max_depth + 1):
        next_frontier: list[str] = []
        for cur in frontier:
            if (depth > 1 or damp_focal_hubs) and len(rev_adj.get(cur, ())) >= _HUB_IN_DEGREE:
                _record_damped(nodes.get(cur), seen_damped, damped)
                continue
            next_frontier.extend(
                _expand_reverse_node(
                    cur,
                    depth=depth,
                    nodes=nodes,
                    rev_adj=rev_adj,
                    visited=visited,
                    impacted=impacted,
                    seen_damped=seen_damped,
                    damped=damped,
                )
            )
        if not next_frontier:
            break
        frontier = next_frontier
    return impacted, tuple(sorted(damped))


def _classify_symbol_bucket(
    sym: SymbolMatch,
    *,
    crates: set[str],
    rust_files: set[str],
    py_files: set[str],
    unit_depths: dict[str, int],
    int_depths: dict[str, int],
    docs: list[SymbolMatch],
    seen_docs: set[str],
) -> None:
    fp = sym.file_path
    if (cr := extract_rust_crate(fp)) is not None:
        crates.add(cr)
        rust_files.add(fp)
    elif is_doc_path(fp) or sym.kind == "DOC_SECTION":
        if sym.symbol_key not in seen_docs:
            seen_docs.add(sym.symbol_key)
            docs.append(sym)
    elif is_integration_test_path(fp):
        _record_path_depth(int_depths, fp, sym.depth)
    elif is_unit_test_path(fp):
        _record_path_depth(unit_depths, fp, sym.depth)
    elif fp.endswith((".py", ".pyi")):
        py_files.add(fp)


def _partition_impact(
    impacted: Sequence[SymbolMatch],
    seed_files: Sequence[str] = (),
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[SymbolMatch, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[SymbolMatch, ...],
]:
    crates: set[str] = set()
    rust_files: set[str] = set()
    ffi_hops = tuple(sym for sym in impacted if sym.edge_kind == "FFI_BINDS")
    py_files: set[str] = set()
    unit_depths: dict[str, int] = {}
    int_depths: dict[str, int] = {}
    docs: list[SymbolMatch] = []
    seen_docs: set[str] = set()

    for fp in seed_files:
        if (cr := extract_rust_crate(fp)) is not None:
            crates.add(cr)
            rust_files.add(fp)
        elif fp.endswith((".py", ".pyi")):
            py_files.add(fp)

    for sym in impacted:
        _classify_symbol_bucket(
            sym,
            crates=crates,
            rust_files=rust_files,
            py_files=py_files,
            unit_depths=unit_depths,
            int_depths=int_depths,
            docs=docs,
            seen_docs=seen_docs,
        )

    ordered_unit = tuple(p for p, _ in sorted(unit_depths.items(), key=lambda kv: (kv[1], kv[0])))
    direct_unit = tuple(sorted(p for p, d in unit_depths.items() if d == 1))
    ordered_int = tuple(p for p, _ in sorted(int_depths.items(), key=lambda kv: (kv[1], kv[0])))
    direct_int = tuple(sorted(p for p, d in int_depths.items() if d == 1))
    return (
        tuple(sorted(crates)),
        tuple(sorted(rust_files)),
        ffi_hops,
        tuple(sorted(py_files)),
        ordered_unit,
        ordered_int,
        direct_unit,
        direct_int,
        tuple(sorted(docs, key=lambda d: (d.file_path, d.start_line))),
    )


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
            rust_crates=(),
            rust_files=(),
            ffi_hops=(),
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
            rust_crates=(),
            rust_files=(),
            ffi_hops=(),
            python_files=(),
            unit_tests=(),
            integration_tests=(),
            affected_docs=(),
            max_depth=max_depth,
        )
    nodes = await load_effective_nodes(pool, ws)
    edges = await load_effective_edges(pool, ws)
    rev_adj = _build_reverse_adj(edges)
    focal_slice = (focal[0],)
    impacted, hub_damped = _bfs_reverse(
        [focal[0].symbol_key], nodes, rev_adj, max_depth=max_depth, damp_focal_hubs=False
    )
    crates, rs_files, ffi, py_files, unit_t, int_t, _, _, docs = _partition_impact(impacted)
    return ImpactResult(
        focal_symbols=focal_slice,
        impacted=tuple(impacted),
        rust_crates=crates,
        rust_files=rs_files,
        ffi_hops=ffi,
        python_files=py_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        affected_docs=docs,
        max_depth=max_depth,
        hub_damped=hub_damped,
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


async def find_affected(
    pool: Pool,
    files: Sequence[str],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    max_depth: int = 4,
) -> AffectedResult:
    spans = merge_file_specs(files)
    changed_files = tuple(s.file_path for s in spans)
    ws = await resolve_workspace(pool, repo_key=repo_key, workspace=workspace)
    if ws is None or not spans:
        return AffectedResult(
            changed_files=changed_files,
            rust_crates=(),
            ffi_hops=(),
            python_files=(),
            unit_tests=(),
            integration_tests=(),
            affected_docs=(),
            max_depth=max_depth,
        )
    nodes = await load_effective_nodes(pool, ws)
    edges = await load_effective_edges(pool, ws)
    rev_adj = _build_reverse_adj(edges)
    seed_keys, changed_syms = _select_seeds_for_spans(nodes, spans)
    unreferenced = tuple(
        s for s in changed_syms if _is_dead_candidate(s) and not rev_adj.get(s.symbol_key)
    )
    impacted, hub_damped = _bfs_reverse(
        seed_keys, nodes, rev_adj, max_depth=max_depth, damp_focal_hubs=len(seed_keys) > 1
    )
    crates, _, ffi, py_files, unit_t, int_t, d_unit, d_int, docs = _partition_impact(
        impacted, changed_files
    )
    cmds = _build_suggested_commands(
        changed_files=changed_files,
        rust_crates=crates,
        ffi_hops=ffi,
        unit_tests=unit_t,
        integration_tests=int_t,
    )
    return AffectedResult(
        changed_files=changed_files,
        rust_crates=crates,
        ffi_hops=ffi,
        python_files=py_files,
        unit_tests=unit_t,
        integration_tests=int_t,
        affected_docs=docs,
        max_depth=max_depth,
        hub_damped=hub_damped,
        direct_unit_tests=d_unit,
        direct_integration_tests=d_int,
        changed_symbols=tuple(changed_syms),
        unreferenced_changed=unreferenced,
        suggested_commands=cmds,
    )
