"""Copy-on-Write workspace resolution and overlay CTE bundles for `cg`."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._types import (
    SymbolMatch,
    edge_kind_name,
    file_priority_rank,
    is_doc_path,
    is_test_path,
    kind_name,
    language_name,
)
from pgdorm.codegraph._schema import (
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    GraphFile,
    NodeKindType,
    SymbolEdge,
    SymbolNode,
    symbol_meta_from_raw,
)
from pgdorm.codegraph._sync import BASE_WORKSPACE, WorkspaceScope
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

NODE_COLS = (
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
    SymbolNode.cognitive_complexity,
    SymbolNode.param_count,
    SymbolNode.hotspot_score,
    SymbolNode.metadata_json,
)

NODE_CTE_COLS = (*NODE_COLS, SymbolNode.search_tsv)

EDGE_COLS = (
    SymbolEdge.file_path,
    SymbolEdge.source_key,
    SymbolEdge.target_key,
    SymbolEdge.edge_kind_type_id,
    SymbolEdge.line,
    SymbolEdge.confidence,
    SymbolEdge.detail,
)

FILE_COLS = (
    GraphFile.file_path,
    GraphFile.source_text,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedWorkspace:
    """Resolved workspace ids for base or CoW overlay queries."""

    repo_id: int
    repo_key: str
    root_path: str
    workspace: str
    ws_id: int
    base_ws_id: int | None
    is_base: bool
    fallback_to_base: bool = False

    @property
    def is_overlay(self) -> bool:
        return not self.is_base and not self.fallback_to_base and self.base_ws_id is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class OverlayBundle:
    """Shared CTE instances for one query so `overridden_files` has single identity."""

    overridden: Cte | None
    files: Cte
    nodes: Cte
    edges: Cte


async def resolve_workspace_scope(
    pool: Pool,
    scope: WorkspaceScope,
) -> ResolvedWorkspace | None:
    repo_row = await pool.one_or_none(
        select(CodeRepo)
        .columns(CodeRepo.code_repo_id, CodeRepo.root_path)
        .where(CodeRepo.repo_key == scope.repo_key)
    )
    if repo_row is None:
        return None
    repo_id = int(repo_row[0])
    root_path = str(repo_row[1])

    ws_rows = await pool.all(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id, CodeWorkspace.name, CodeWorkspace.is_base)
        .where(
            (CodeWorkspace.code_repo_id == repo_id)
            & CodeWorkspace.name.in_any((scope.workspace, BASE_WORKSPACE))
        )
    )
    by_name = {str(r[1]): (int(r[0]), bool(r[2])) for r in ws_rows}
    base_entry = by_name.get(BASE_WORKSPACE)
    base_ws_id = base_entry[0] if base_entry is not None else None
    if scope.workspace not in by_name:
        if base_ws_id is None:
            return None
        return ResolvedWorkspace(
            repo_id=repo_id,
            repo_key=scope.repo_key,
            root_path=root_path,
            workspace=scope.workspace,
            ws_id=base_ws_id,
            base_ws_id=base_ws_id,
            is_base=False,
            fallback_to_base=True,
        )
    ws_id, is_base = by_name[scope.workspace]
    return ResolvedWorkspace(
        repo_id=repo_id,
        repo_key=scope.repo_key,
        root_path=root_path,
        workspace=scope.workspace,
        ws_id=ws_id,
        base_ws_id=base_ws_id,
        is_base=is_base,
    )


def build_overlay_bundle(scope: ResolvedWorkspace) -> OverlayBundle:
    ws_nodes = (
        select(SymbolNode)
        .columns(*NODE_CTE_COLS)
        .where(SymbolNode.code_workspace_id == scope.ws_id)
    )
    ws_edges = (
        select(SymbolEdge).columns(*EDGE_COLS).where(SymbolEdge.code_workspace_id == scope.ws_id)
    )

    if not scope.is_overlay:
        base_only_files = (
            select(GraphFile).columns(*FILE_COLS).where(GraphFile.code_workspace_id == scope.ws_id)
        )
        return OverlayBundle(
            overridden=None,
            files=cte("effective_files", base_only_files, materialized=False),
            nodes=cte("effective_nodes", ws_nodes, materialized=False),
            edges=cte("effective_edges", ws_edges, materialized=False),
        )

    assert scope.base_ws_id is not None
    ws_files = (
        select(GraphFile)
        .columns(*FILE_COLS)
        .where((GraphFile.code_workspace_id == scope.ws_id) & ~GraphFile.is_tombstone)
    )
    overridden = cte(
        "overridden_files",
        select(GraphFile)
        .columns(GraphFile.file_path)
        .where(GraphFile.code_workspace_id == scope.ws_id),
        materialized=True,
    )
    base_files = (
        select(GraphFile)
        .columns(*FILE_COLS)
        .where(
            (GraphFile.code_workspace_id == scope.base_ws_id)
            & not_exists(
                select(overridden)
                .columns(lit(1))
                .where(overridden[GraphFile.file_path] == GraphFile.file_path)
            )
        )
    )
    base_nodes = (
        select(SymbolNode)
        .columns(*NODE_CTE_COLS)
        .where(
            (SymbolNode.code_workspace_id == scope.base_ws_id)
            & not_exists(
                select(overridden)
                .columns(lit(1))
                .where(overridden[GraphFile.file_path] == SymbolNode.file_path)
            )
        )
    )
    base_edges = (
        select(SymbolEdge)
        .columns(*EDGE_COLS)
        .where(
            (SymbolEdge.code_workspace_id == scope.base_ws_id)
            & not_exists(
                select(overridden)
                .columns(lit(1))
                .where(overridden[GraphFile.file_path] == SymbolEdge.file_path)
            )
        )
    )
    return OverlayBundle(
        overridden=overridden,
        files=cte("effective_files", union_all(ws_files, base_files), materialized=False),
        nodes=cte("effective_nodes", union_all(ws_nodes, base_nodes), materialized=False),
        edges=cte("effective_edges", union_all(ws_edges, base_edges), materialized=False),
    )


def _opt_int(val: object) -> int | None:
    return int(str(val)) if val is not None else None


def row_to_symbol_match(
    row: tuple[object, ...],
    *,
    depth: int = 0,
    edge_kind: str = "",
    line: int = 0,
) -> SymbolMatch:
    return SymbolMatch(
        symbol_key=str(row[0]),
        name=str(row[1]),
        qualified_name=str(row[2]),
        kind=kind_name(int(str(row[3]))),
        language=language_name(int(str(row[4]))),
        file_path=str(row[5]),
        start_line=int(str(row[6])),
        end_line=int(str(row[7])),
        signature=str(row[8]),
        is_exported=bool(row[9]),
        depth=depth,
        edge_kind=edge_kind,
        line=line,
        cognitive_complexity=_opt_int(row[10]) if len(row) > 10 else None,
        param_count=_opt_int(row[11]) if len(row) > 11 else None,
        hotspot_score=_opt_int(row[12]) if len(row) > 12 else None,
        metadata=symbol_meta_from_raw(row[13]) if len(row) > 13 else symbol_meta_from_raw(None),
    )


def row_to_neighbor_match(row: tuple[object, ...]) -> SymbolMatch:
    n = len(NODE_COLS)
    return row_to_symbol_match(
        row[:n],
        edge_kind=edge_kind_name(int(str(row[n]))),
        line=int(str(row[n + 1])),
    )


def _match_tier(sym: SymbolMatch, needle: str) -> int:
    if not needle or sym.symbol_key == needle:
        return 0
    if sym.qualified_name == needle:
        return 1
    if sym.name == needle:
        return 2
    file_name = sym.file_path.rsplit("/", maxsplit=1)[-1]
    file_stem = file_name.rsplit(".", maxsplit=1)[0]
    if needle in (sym.file_path, file_name, file_stem):
        return 3
    needle_lower = needle.lower()
    if needle_lower in (sym.name.lower(), file_name.lower()):
        return 4
    return (
        5 if needle_lower in sym.name.lower() or needle_lower in sym.qualified_name.lower() else 6
    )


def _is_private_stub(sym: SymbolMatch) -> bool:
    return sym.file_path.endswith(".pyi") and not sym.is_exported


def select_explore_matches(
    matches: Sequence[SymbolMatch],
    limit: int,
    *,
    include_docs: bool = False,
    include_tests: bool = False,
) -> list[SymbolMatch]:
    """Prefer implementation code over private `.pyi` stubs, docs, and tests unless opted in."""
    no_stubs = [
        m
        for m in matches
        if not (
            _is_private_stub(m)
            and (m.kind == NodeKindType.TYPE_ALIAS.name or m.name.startswith("_"))
        )
    ]
    base = no_stubs or list(matches)
    filtered = [
        m
        for m in base
        if (include_docs or not is_doc_path(m.file_path))
        and (include_tests or not is_test_path(m.file_path))
    ]
    pool = filtered or base
    return pool[: max(0, limit)]


def symbol_sort_key(
    sym: SymbolMatch,
    *,
    focal_query: str = "",
) -> tuple[int, int, int, int, str, int]:
    """Deterministic ranking: exact matches -> impl files -> exported before private stubs."""
    is_file = 1 if sym.kind == NodeKindType.FILE.name else 0
    is_private_stub = 1 if _is_private_stub(sym) else 0
    return (
        _match_tier(sym, focal_query),
        is_file,
        file_priority_rank(sym.file_path),
        is_private_stub,
        sym.file_path,
        sym.start_line,
    )


def escape_like(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True, kw_only=True, slots=True)
class EdgeHopSpec:
    """Parameters for one level-synchronous CoW-aware frontier edge expansion query."""

    frontier: tuple[str, ...]
    fwd_ids: tuple[EdgeKindType, ...]
    rev_ids: tuple[EdgeKindType, ...]
    include_tests: bool = True


def _edge_hop_branch(
    ws_id: int,
    spec: EdgeHopSpec,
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


def build_edge_hop_query(
    scope: ResolvedWorkspace,
    spec: EdgeHopSpec,
) -> SetOp[ResultRow] | WithQuery[ResultRow]:
    """Build an index-pushed forward+reverse edge hop query for base or CoW overlay scopes."""
    if not scope.is_overlay:
        fwd = _edge_hop_branch(scope.ws_id, spec, forward=True)
        rev = _edge_hop_branch(scope.ws_id, spec, forward=False)
        return union_all(fwd, rev)
    assert scope.base_ws_id is not None
    overridden = cte(
        "overridden_files",
        select(GraphFile)
        .columns(GraphFile.file_path)
        .where(GraphFile.code_workspace_id == scope.ws_id),
        materialized=True,
    )
    ws_fwd = _edge_hop_branch(scope.ws_id, spec, forward=True)
    base_fwd = _edge_hop_branch(scope.base_ws_id, spec, forward=True, overridden=overridden)
    ws_rev = _edge_hop_branch(scope.ws_id, spec, forward=False)
    base_rev = _edge_hop_branch(scope.base_ws_id, spec, forward=False, overridden=overridden)
    return with_(
        overridden,
        query=union_all(union_all(ws_fwd, base_fwd), union_all(ws_rev, base_rev)),
    )


async def hydrate_symbols(
    pool: Pool,
    scope: ResolvedWorkspace,
    keys: tuple[str, ...],
) -> dict[str, SymbolMatch]:
    """Hydrate `SymbolMatch` records for a set of symbol keys under `scope`."""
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
