"""Copy-on-Write workspace resolution and overlay CTE bundles for `cg`."""

from dataclasses import dataclass

from pgdorm.codegraph._query._types import (
    SymbolMatch,
    edge_kind_name,
    file_priority_rank,
    kind_name,
    language_name,
)
from pgdorm.codegraph._schema import (
    CodeRepo,
    CodeWorkspace,
    GraphFile,
    NodeKindType,
    SymbolEdge,
    SymbolNode,
)
from pgdorm.codegraph._sync import BASE_WORKSPACE
from pgdorm.query import Cte, cte, lit, not_exists, select, union_all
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
)

EDGE_COLS = (
    SymbolEdge.file_path,
    SymbolEdge.source_key,
    SymbolEdge.target_key,
    SymbolEdge.edge_kind_type_id,
    SymbolEdge.line,
)

FILE_COLS = (
    GraphFile.file_path,
    GraphFile.source_text,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class WorkspaceScope:
    """Resolved workspace ids for base or CoW overlay queries."""

    repo_id: int
    repo_key: str
    root_path: str
    workspace: str
    ws_id: int
    base_ws_id: int | None
    is_base: bool

    @property
    def is_overlay(self) -> bool:
        return not self.is_base and self.base_ws_id is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class OverlayBundle:
    """Shared CTE instances for one query so `overridden_files` has single identity."""

    overridden: Cte | None
    files: Cte
    nodes: Cte
    edges: Cte


async def resolve_workspace_scope(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> WorkspaceScope | None:
    repo_row = await pool.one_or_none(
        select(CodeRepo)
        .columns(CodeRepo.code_repo_id, CodeRepo.root_path)
        .where(CodeRepo.repo_key == repo_key)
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
            & CodeWorkspace.name.in_any((workspace, BASE_WORKSPACE))
        )
    )
    by_name = {str(r[1]): (int(r[0]), bool(r[2])) for r in ws_rows}
    if workspace not in by_name:
        return None
    ws_id, is_base = by_name[workspace]
    base_entry = by_name.get(BASE_WORKSPACE)
    base_ws_id = base_entry[0] if base_entry is not None else None
    return WorkspaceScope(
        repo_id=repo_id,
        repo_key=repo_key,
        root_path=root_path,
        workspace=workspace,
        ws_id=ws_id,
        base_ws_id=base_ws_id,
        is_base=is_base,
    )


def build_overlay_bundle(scope: WorkspaceScope) -> OverlayBundle:
    ws_nodes = (
        select(SymbolNode).columns(*NODE_COLS).where(SymbolNode.code_workspace_id == scope.ws_id)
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
            files=cte("effective_files", base_only_files, materialized=True),
            nodes=cte("effective_nodes", ws_nodes, materialized=True),
            edges=cte("effective_edges", ws_edges, materialized=True),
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
        .columns(*NODE_COLS)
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
        files=cte("effective_files", union_all(ws_files, base_files), materialized=True),
        nodes=cte("effective_nodes", union_all(ws_nodes, base_nodes), materialized=True),
        edges=cte("effective_edges", union_all(ws_edges, base_edges), materialized=True),
    )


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
    )


def row_to_neighbor_match(row: tuple[object, ...]) -> SymbolMatch:
    return row_to_symbol_match(
        row[:10],
        edge_kind=edge_kind_name(int(str(row[10]))),
        line=int(str(row[11])),
    )


def symbol_sort_key(
    sym: SymbolMatch,
    *,
    focal_query: str = "",
) -> tuple[int, int, int, str, int]:
    """Deterministic ranking: exact matches -> impl files -> path:line."""
    if not focal_query or sym.symbol_key == focal_query:
        exact = 0
    elif sym.qualified_name == focal_query:
        exact = 1
    elif sym.name == focal_query:
        exact = 2
    else:
        exact = 3
    is_file = 1 if sym.kind == NodeKindType.FILE.name else 0
    return (
        exact,
        is_file,
        file_priority_rank(sym.file_path),
        sym.file_path,
        sym.start_line,
    )


def escape_like(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
