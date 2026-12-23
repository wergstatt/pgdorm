"""Level-synchronous frontier BFS impact and affected-file analysis for `pgdorm.codegraph`."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm.codegraph._query._inspect import resolve_focal_symbols
from pgdorm.codegraph._query._overlay import (
    EdgeHopSpec,
    ResolvedWorkspace,
    build_edge_hop_query,
    build_overlay_bundle,
    hydrate_symbols,
    resolve_workspace_scope,
    symbol_sort_key,
)
from pgdorm.codegraph._query._spans import merge_file_specs, select_span_seeds
from pgdorm.codegraph._query._types import (
    NEIGHBORHOOD_EDGE_IDS,
    AffectedResult,
    ImpactResult,
    SymbolMatch,
    edge_kind_name,
    extract_rust_crate,
    is_doc_path,
    is_integration_test_path,
    is_test_path,
    is_unit_test_path,
    kind_name,
)
from pgdorm.codegraph._schema import (
    EdgeKindType,
    LanguageType,
    NodeKindType,
    SymbolEdge,
    SymbolNode,
)
from pgdorm.codegraph._sync import BASE_WORKSPACE, WorkspaceScope
from pgdorm.query import select, with_
from pgdorm.runtime import Pool

HUB_FANIN_THRESHOLD = 40
_FFI_ONLY_EDGE_IDS: tuple[EdgeKindType, ...] = (EdgeKindType.FFI_BINDS,)


def _expand_impact_level(
    rows: Sequence[tuple[object, ...]],
    discovered: dict[str, tuple[str, int, int]],
    seed_set: frozenset[str],
    *,
    depth: int,
    damp_hubs: bool,
) -> tuple[tuple[str, ...], set[str]]:
    grouped: dict[str, list[tuple[str, str, int]]] = {}
    for row in rows:
        from_key = str(row[0])
        to_key = str(row[1])
        ek_name = edge_kind_name(int(str(row[2])))
        line = int(str(row[3]))
        grouped.setdefault(from_key, []).append((to_key, ek_name, line))

    damped_keys: set[str] = set()
    next_nodes: set[str] = set()
    for from_key in sorted(grouped):
        outgoing = grouped[from_key]
        if damp_hubs and len(outgoing) > HUB_FANIN_THRESHOLD:
            damped_keys.add(from_key)
            continue
        for to_key, ek_name, line in sorted(outgoing):
            if to_key in seed_set or to_key in discovered:
                continue
            discovered[to_key] = (ek_name, line, depth)
            next_nodes.add(to_key)
    return tuple(sorted(next_nodes)), damped_keys


async def _walk_impact(
    pool: Pool,
    scope: ResolvedWorkspace,
    seed_keys: tuple[str, ...],
    *,
    max_depth: int,
) -> tuple[list[SymbolMatch], tuple[str, ...]]:
    if not seed_keys or max_depth <= 0:
        return [], ()
    seed_set = frozenset(seed_keys)
    frontier = tuple(sorted(seed_set))
    discovered: dict[str, tuple[str, int, int]] = {}
    damped_keys: set[str] = set()

    for depth in range(1, max_depth + 1):
        if not frontier:
            break
        rows = await pool.all(
            build_edge_hop_query(
                scope,
                EdgeHopSpec(
                    frontier=frontier,
                    fwd_ids=_FFI_ONLY_EDGE_IDS,
                    rev_ids=NEIGHBORHOOD_EDGE_IDS,
                    include_tests=True,
                ),
            )
        )
        frontier, level_damped = _expand_impact_level(
            rows,
            discovered,
            seed_set,
            depth=depth,
            damp_hubs=depth > 1,
        )
        damped_keys.update(level_damped)

    if not discovered:
        return [], ()
    hydrated = await hydrate_symbols(pool, scope, tuple(sorted(discovered)))
    items = [
        replace(sym, edge_kind=ek_name, line=line, depth=depth)
        for key, (ek_name, line, depth) in discovered.items()
        if (sym := hydrated.get(key)) is not None
    ]
    items.sort(key=lambda s: (s.depth, *symbol_sort_key(s)))
    damped = tuple(
        sorted(sym.qualified_name or sym.name for k in damped_keys if (sym := hydrated.get(k)))
    )
    return items, damped


def _record_path_depth(
    mapping: dict[str, int],
    path: str,
    depth: int,
) -> None:
    prev = mapping.get(path)
    if prev is None or depth < prev:
        mapping[path] = depth


def _categorize_impact(
    impacted: Sequence[SymbolMatch],
    *,
    seed_files: Sequence[str] = (),
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[SymbolMatch, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[SymbolMatch, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    rust_crates: set[str] = set()
    rust_files: set[str] = set()
    ffi_hops: list[SymbolMatch] = []
    python_files: set[str] = set()
    unit_depth: dict[str, int] = {}
    int_depth: dict[str, int] = {}
    docs: list[SymbolMatch] = []

    def classify_path(fp: str, depth: int) -> None:
        if crate := extract_rust_crate(fp):
            rust_crates.add(crate)
        if fp.endswith(".rs"):
            rust_files.add(fp)
        elif is_integration_test_path(fp):
            _record_path_depth(int_depth, fp, depth)
        elif is_unit_test_path(fp):
            _record_path_depth(unit_depth, fp, depth)
        elif fp.endswith((".py", ".pyi")):
            python_files.add(fp)

    for fp in seed_files:
        classify_path(fp, 0)

    for sym in impacted:
        classify_path(sym.file_path, sym.depth)
        if sym.edge_kind == EdgeKindType.FFI_BINDS.name:
            ffi_hops.append(sym)
        if sym.kind == NodeKindType.DOC_SECTION.name or is_doc_path(sym.file_path):
            docs.append(sym)

    unit_sorted = tuple(sorted(unit_depth, key=lambda fp: (unit_depth[fp], fp)))
    int_sorted = tuple(sorted(int_depth, key=lambda fp: (int_depth[fp], fp)))
    direct_unit = tuple(sorted(fp for fp, d in unit_depth.items() if d == 1))
    direct_int = tuple(sorted(fp for fp, d in int_depth.items() if d == 1))
    return (
        tuple(sorted(rust_crates)),
        tuple(sorted(rust_files)),
        tuple(ffi_hops),
        tuple(sorted(python_files)),
        unit_sorted,
        int_sorted,
        tuple(docs),
        direct_unit,
        direct_int,
    )


async def compute_impact(
    pool: Pool,
    symbol_or_name: str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    max_depth: int = 4,
) -> ImpactResult:
    scope = await resolve_workspace_scope(
        pool, WorkspaceScope(repo_key=repo_key, workspace=workspace)
    )
    if scope is None:
        return ImpactResult(
            focal_symbols=(), impacted=(), rust_crates=(), rust_files=(), ffi_hops=(),
            python_files=(), unit_tests=(), integration_tests=(), affected_docs=(),
            max_depth=max_depth,
        )  # fmt: skip
    focals = await resolve_focal_symbols(pool, scope, symbol_or_name)
    impacted, hub_damped = await _walk_impact(
        pool,
        scope,
        tuple(s.symbol_key for s in focals),
        max_depth=max_depth,
    )
    (rust_crates, rust_files, ffi_hops, py_files, unit_tests, int_tests, docs, _, _) = (
        _categorize_impact(impacted)
    )
    return ImpactResult(
        focal_symbols=tuple(focals),
        impacted=tuple(impacted),
        rust_crates=rust_crates,
        rust_files=rust_files,
        ffi_hops=ffi_hops,
        python_files=py_files,
        unit_tests=unit_tests,
        integration_tests=int_tests,
        affected_docs=docs,
        max_depth=max_depth,
        hub_damped=hub_damped,
    )


_DEAD_CANDIDATE_KINDS: frozenset[str] = frozenset(
    {NodeKindType.FUNCTION.name, NodeKindType.METHOD.name}
)
_RUST_TRAIT_METHODS: frozenset[str] = frozenset(
    {
        "as_mut",
        "as_ref",
        "clone",
        "cmp",
        "default",
        "deref",
        "deref_mut",
        "drop",
        "eq",
        "fmt",
        "from",
        "hash",
        "index",
        "index_mut",
        "into",
        "ne",
        "next",
        "partial_cmp",
        "poll",
        "try_from",
    }
)


def _is_dead_candidate(sym: SymbolMatch) -> bool:
    if sym.is_exported or sym.kind not in _DEAD_CANDIDATE_KINDS:
        return False
    if is_test_path(sym.file_path) or is_doc_path(sym.file_path):
        return False
    if sym.language == LanguageType.RUST.name and sym.name in _RUST_TRAIT_METHODS:
        return False
    return not (sym.name.startswith("__") and sym.name.endswith("__"))


async def _find_unreferenced_changed(
    pool: Pool,
    scope: ResolvedWorkspace,
    candidates: Sequence[SymbolMatch],
) -> tuple[SymbolMatch, ...]:
    cand_map = {s.symbol_key: s for s in candidates if _is_dead_candidate(s)}
    if not cand_map:
        return ()
    bundle = build_overlay_bundle(scope)
    edges = bundle.edges
    rows = await pool.all(
        with_(
            edges,
            query=(
                select(edges)
                .columns(edges[SymbolEdge.target_key])
                .where(
                    edges[SymbolEdge.target_key].in_any(tuple(sorted(cand_map)))
                    & edges[SymbolEdge.edge_kind_type_id].in_any(NEIGHBORHOOD_EDGE_IDS)
                )
                .distinct()
            ),
        )
    )
    referenced = {str(r[0]) for r in rows}
    dead = [sym for key, sym in cand_map.items() if key not in referenced]
    dead.sort(key=lambda s: (s.file_path, s.start_line, s.name))
    return tuple(dead)


def _build_suggested_commands(
    changed_files: Sequence[str],
    rust_crates: Sequence[str],
    ffi_hops: Sequence[SymbolMatch],
    unit_tests: Sequence[str],
    integration_tests: Sequence[str],
) -> tuple[str, ...]:
    cmds: list[str] = [
        f'PATH="/opt/homebrew/opt/rustup/bin:$PATH" cargo test -p {crate}'
        for crate in rust_crates
        if crate != "pgdorm-py"
    ]
    rust_touched = any(f.startswith("crates/") for f in changed_files)
    if rust_touched and (ffi_hops or unit_tests or integration_tests):
        cmds.append('PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop')
    if unit_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(unit_tests[:15])}")
    if integration_tests:
        cmds.append(f"uv run --no-sync pytest -q {' '.join(integration_tests[:10])}")
    py_changed = [f for f in changed_files if f.endswith((".py", ".pyi")) and not is_doc_path(f)]
    if py_changed:
        cmds.append(f"uv run --no-sync ruff check {' '.join(py_changed[:20])}")
    return tuple(cmds)


async def find_affected(
    pool: Pool,
    files: Sequence[str],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
    max_depth: int = 4,
) -> AffectedResult:
    spans = merge_file_specs(files)
    normalized = tuple(sp.file_path for sp in spans)
    if not normalized:
        return AffectedResult(
            changed_files=(), rust_crates=(), ffi_hops=(), python_files=(),
            unit_tests=(), integration_tests=(), affected_docs=(), max_depth=max_depth,
        )  # fmt: skip
    scope = await resolve_workspace_scope(
        pool, WorkspaceScope(repo_key=repo_key, workspace=workspace)
    )
    if scope is None:
        return AffectedResult(
            changed_files=normalized, rust_crates=(), ffi_hops=(), python_files=(),
            unit_tests=(), integration_tests=(), affected_docs=(), max_depth=max_depth,
        )  # fmt: skip
    bundle = build_overlay_bundle(scope)
    nodes = bundle.nodes
    rows = await pool.all(
        with_(
            nodes,
            query=(
                select(nodes)
                .columns(
                    nodes[SymbolNode.symbol_key],
                    nodes[SymbolNode.file_path],
                    nodes[SymbolNode.node_kind_type_id],
                    nodes[SymbolNode.start_line],
                    nodes[SymbolNode.end_line],
                )
                .where(nodes[SymbolNode.file_path].in_any(normalized))
            ),
        )
    )
    by_file: dict[str, list[tuple[str, str, int, int]]] = {}
    for r in rows:
        skey, fp, kind_s = str(r[0]), str(r[1]), kind_name(int(str(r[2])))
        by_file.setdefault(fp, []).append((skey, kind_s, int(str(r[3])), int(str(r[4]))))
    seed_set: set[str] = set()
    for span in spans:
        seed_set.update(select_span_seeds(by_file.get(span.file_path, ()), span))
    seed_keys = tuple(sorted(seed_set))
    hydrated = await hydrate_symbols(pool, scope, seed_keys) if seed_keys else {}
    changed_symbols = tuple(
        sorted(
            (
                hydrated[k]
                for k in seed_keys
                if k in hydrated and hydrated[k].kind != NodeKindType.FILE.name
            ),
            key=lambda s: (s.file_path, s.start_line, s.name),
        )
    )
    unreferenced = await _find_unreferenced_changed(pool, scope, changed_symbols)
    impacted, hub_damped = await _walk_impact(pool, scope, seed_keys, max_depth=max_depth)
    (rust_crates, _, ffi_hops, py_files, unit_tests, int_tests, docs, direct_unit, direct_int) = (
        _categorize_impact(impacted, seed_files=normalized)
    )
    suggested = _build_suggested_commands(normalized, rust_crates, ffi_hops, unit_tests, int_tests)
    return AffectedResult(
        changed_files=normalized,
        rust_crates=rust_crates,
        ffi_hops=ffi_hops,
        python_files=py_files,
        unit_tests=unit_tests,
        integration_tests=int_tests,
        affected_docs=docs,
        max_depth=max_depth,
        hub_damped=hub_damped,
        direct_unit_tests=direct_unit,
        direct_integration_tests=direct_int,
        changed_symbols=changed_symbols,
        unreferenced_changed=unreferenced,
        suggested_commands=suggested,
    )
