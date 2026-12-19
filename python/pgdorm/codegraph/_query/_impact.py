"""Recursive CTE impact and affected-file analysis for `pgdorm.codegraph`."""

from collections.abc import Sequence

from pgdorm.codegraph._query._inspect import resolve_focal_symbols
from pgdorm.codegraph._query._overlay import (
    NODE_COLS,
    WorkspaceScope,
    build_overlay_bundle,
    resolve_workspace_scope,
    row_to_symbol_match,
    symbol_sort_key,
)
from pgdorm.codegraph._query._spans import merge_file_specs, select_span_seeds
from pgdorm.codegraph._query._types import (
    REVERSE_IMPACT_EDGE_IDS,
    AffectedResult,
    ImpactResult,
    SymbolMatch,
    edge_kind_name,
    extract_rust_crate,
    is_doc_path,
    is_integration_test_path,
    is_unit_test_path,
    kind_name,
)
from pgdorm.codegraph._schema import EdgeKindType, NodeKindType, SymbolEdge, SymbolNode
from pgdorm.codegraph._sync import BASE_WORKSPACE
from pgdorm.enums import JoinKind
from pgdorm.query import (
    ResultRow,
    WithQuery,
    count,
    cte,
    lit,
    not_exists,
    recursive_cte,
    select,
    union_all,
    with_,
)
from pgdorm.runtime import Pool

HUB_FANIN_THRESHOLD = 40


def _build_impact_query(
    scope: WorkspaceScope,
    seed_keys: tuple[str, ...],
    *,
    max_depth: int,
) -> WithQuery[ResultRow]:
    bundle = build_overlay_bundle(scope)
    nodes = bundle.nodes
    edges = bundle.edges

    # Changing target impacts source across dependency, table-query, and doc edges.
    rev_edges = (
        select(edges)
        .columns(
            edges[SymbolEdge.target_key].alias("from_key"),
            edges[SymbolEdge.source_key].alias("to_key"),
            edges[SymbolEdge.edge_kind_type_id].alias("edge_kind_type_id"),
            edges[SymbolEdge.line].alias("line"),
        )
        .where(
            edges[SymbolEdge.edge_kind_type_id].in_any(
                (*REVERSE_IMPACT_EDGE_IDS, EdgeKindType.FFI_BINDS)
            )
        )
    )
    # FFI_BINDS links Rust exports -> Python .pyi stubs, so propagate forward too.
    fwd_ffi_edges = (
        select(edges)
        .columns(
            edges[SymbolEdge.source_key].alias("from_key"),
            edges[SymbolEdge.target_key].alias("to_key"),
            edges[SymbolEdge.edge_kind_type_id].alias("edge_kind_type_id"),
            edges[SymbolEdge.line].alias("line"),
        )
        .where(edges[SymbolEdge.edge_kind_type_id] == EdgeKindType.FFI_BINDS)
    )
    prop_edges = cte("prop_edges", union_all(rev_edges, fwd_ffi_edges), materialized=True)

    from_col = lit("", pg_type="text").alias("from_key")
    to_col = lit("", pg_type="text").alias("to_key")
    node_key_col = lit("", pg_type="text").alias("node_key")
    ek_col = lit(0, pg_type="int4").alias("edge_kind_type_id")
    line_col = lit(0, pg_type="int4").alias("line")
    depth_col = lit(1, pg_type="int4").alias("depth")

    hub_nodes = cte(
        "hub_nodes",
        (
            select(prop_edges)
            .columns(prop_edges[from_col].alias("node_key"))
            .group_by(prop_edges[from_col])
            .having(count() > HUB_FANIN_THRESHOLD)
        ),
        materialized=True,
    )

    walk = recursive_cte(
        "impact_walk",
        base=(
            select(prop_edges)
            .columns(
                prop_edges[to_col].alias("node_key"),
                prop_edges[ek_col].alias("edge_kind_type_id"),
                prop_edges[line_col].alias("line"),
                depth_col,
            )
            .where(prop_edges[from_col].in_any(seed_keys))
        ),
        step=lambda self_ref: (
            select(prop_edges)
            .join_cte(self_ref, prop_edges[from_col], self_ref[node_key_col])
            .columns(
                prop_edges[to_col].alias("node_key"),
                prop_edges[ek_col].alias("edge_kind_type_id"),
                prop_edges[line_col].alias("line"),
                (self_ref[depth_col] + 1).alias("depth"),
            )
            .where(
                (self_ref[depth_col] < max_depth)
                & not_exists(
                    select(hub_nodes)
                    .columns(lit(1))
                    .where(hub_nodes[node_key_col] == self_ref[node_key_col])
                )
            )
        ),
        columns=("node_key", "edge_kind_type_id", "line", "depth"),
        cycle=(("node_key",), "is_cycle", "path"),
    )

    node_exprs = tuple(nodes[col] for col in NODE_COLS)
    return with_(
        prop_edges,
        hub_nodes,
        walk,
        nodes,
        query=(
            select(walk)
            .join_cte(nodes, walk[node_key_col], nodes[SymbolNode.symbol_key])
            .join_cte(
                hub_nodes,
                walk[node_key_col],
                hub_nodes[node_key_col],
                kind=JoinKind.LEFT,
            )
            .columns(
                *node_exprs,
                walk[ek_col],
                walk[line_col],
                walk[depth_col],
                hub_nodes[node_key_col].alias("damped_hub"),
            )
            .where(~walk.cycle_flag)
        ),
    )


async def _walk_impact(
    pool: Pool,
    scope: WorkspaceScope,
    seed_keys: tuple[str, ...],
    *,
    max_depth: int,
) -> tuple[list[SymbolMatch], tuple[str, ...]]:
    if not seed_keys or max_depth <= 0:
        return [], ()
    rows = await pool.all(_build_impact_query(scope, seed_keys, max_depth=max_depth))
    seed_set = frozenset(seed_keys)
    best_by_key: dict[str, SymbolMatch] = {}
    damped: set[str] = set()
    for row in rows:
        sym = row_to_symbol_match(
            row[:10],
            edge_kind=edge_kind_name(int(str(row[10]))),
            line=int(str(row[11])),
            depth=int(str(row[12])),
        )
        if sym.symbol_key in seed_set:
            continue
        if row[13] is not None and sym.depth < max_depth:
            damped.add(sym.qualified_name or sym.name)
        prev = best_by_key.get(sym.symbol_key)
        if prev is None or sym.depth < prev.depth:
            best_by_key[sym.symbol_key] = sym
    items = list(best_by_key.values())
    items.sort(key=lambda s: (s.depth, *symbol_sort_key(s)))
    return items, tuple(sorted(damped))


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
    scope = await resolve_workspace_scope(pool, repo_key=repo_key, workspace=workspace)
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
    scope = await resolve_workspace_scope(pool, repo_key=repo_key, workspace=workspace)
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
        fp = str(r[1])
        by_file.setdefault(fp, []).append(
            (str(r[0]), kind_name(int(str(r[2]))), int(str(r[3])), int(str(r[4])))
        )
    seed_set: set[str] = set()
    for span in spans:
        seed_set.update(select_span_seeds(by_file.get(span.file_path, ()), span))
    seed_keys = tuple(sorted(seed_set))
    impacted, hub_damped = await _walk_impact(pool, scope, seed_keys, max_depth=max_depth)
    (rust_crates, _, ffi_hops, py_files, unit_tests, int_tests, docs, direct_unit, direct_int) = (
        _categorize_impact(impacted, seed_files=normalized)
    )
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
    )
