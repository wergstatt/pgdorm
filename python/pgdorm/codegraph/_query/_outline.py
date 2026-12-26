"""File structural outlines, short-container snippets, member queries, and callsite excerpts."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm._compat import frozendict
from pgdorm.codegraph._query._overlay import NODE_COLS, OverlayBundle, row_to_symbol_match
from pgdorm.codegraph._query._types import (
    NEIGHBORHOOD_EDGE_IDS,
    EscapeHatchRef,
    SymbolMatch,
)
from pgdorm.codegraph._schema import EdgeKindType, GraphFile, NodeKindType, SymbolEdge, SymbolNode
from pgdorm.query import count, select, with_
from pgdorm.runtime import Pool

MAX_SNIPPET_LINES = 120
EXPLORE_SNIPPET_LINES = 35
SHORT_CONTAINER_LINES = 40


@dataclass(frozen=True, kw_only=True, slots=True)
class SnippetSpec:
    """Line window configuration for rendering a symbol snippet."""

    max_lines: int = MAX_SNIPPET_LINES
    pad_short: bool = False


DEFAULT_SNIPPET = SnippetSpec()
EXPLORE_SNIPPET = SnippetSpec(max_lines=EXPLORE_SNIPPET_LINES, pad_short=True)


def format_snippet(
    source_text: str,
    start_line: int,
    end_line: int,
    *,
    max_lines: int = MAX_SNIPPET_LINES,
    pad_short: bool = False,
) -> str:
    """Extract a line-numbered source snippet clamped to `max_lines`."""
    if not source_text:
        return ""
    lines = source_text.splitlines()
    if start_line > len(lines):
        return ""
    span = max(1, end_line - start_line + 1)
    pad = 2 if pad_short and span <= 3 else 0
    lo = max(1, start_line - pad)
    hi = min(len(lines), max(start_line, end_line) + pad, lo + max_lines - 1)
    numbered = [f"{ln:>4}| {lines[ln - 1]}" for ln in range(lo, hi + 1)]
    if end_line > hi:
        numbered.append(f"... ({end_line - hi} more lines)")
    return "\n".join(numbered)


def extract_callsite_snippet(source_text: str, line: int, *, radius: int = 1) -> str:
    """Return a compact numbered snippet centered around a callsite line."""
    if not source_text or line <= 0:
        return ""
    lines = source_text.splitlines()
    if line > len(lines):
        return ""
    lo = max(1, line - radius)
    hi = min(len(lines), line + radius)
    return "\n".join(f"    {ln:>4}| {lines[ln - 1]}" for ln in range(lo, hi + 1))


def should_include_container_snippet(sym: SymbolMatch) -> bool:
    """Return True when a non-FILE container is short enough to inline verbatim."""
    return (
        sym.kind != NodeKindType.FILE.name
        and (sym.end_line - sym.start_line + 1) <= SHORT_CONTAINER_LINES
    )


async def fetch_file_sources(
    pool: Pool,
    bundle: OverlayBundle,
    file_paths: Sequence[str],
) -> dict[str, str]:
    """Fetch stored `source_text` for one or more files in a single query."""
    unique_paths = tuple(sorted({p for p in file_paths if p}))
    if not unique_paths:
        return {}
    files = bundle.files
    rows = await pool.all(
        with_(
            files,
            query=(
                select(files)
                .columns(files[GraphFile.file_path], files[GraphFile.source_text])
                .where(files[GraphFile.file_path].in_any(unique_paths))
            ),
        )
    )
    return {str(r[0]): str(r[1]) for r in rows}


async def fetch_members(
    pool: Pool,
    bundle: OverlayBundle,
    owner_key: str,
) -> list[SymbolMatch]:
    """Fetch direct `CONTAINS` member symbols of a container node."""
    nodes = bundle.nodes
    edges = bundle.edges
    node_exprs = tuple(nodes[col] for col in NODE_COLS)
    rows = await pool.all(
        with_(
            nodes,
            edges,
            query=(
                select(edges)
                .join_cte(nodes, edges[SymbolEdge.target_key], nodes[SymbolNode.symbol_key])
                .columns(*node_exprs)
                .where(
                    (edges[SymbolEdge.source_key] == owner_key)
                    & (edges[SymbolEdge.edge_kind_type_id] == EdgeKindType.CONTAINS)
                )
            ),
        )
    )
    members = [row_to_symbol_match(r) for r in rows]
    members.sort(key=lambda s: (s.start_line, s.name))
    return members


async def fetch_escape_hatches(
    pool: Pool,
    bundle: OverlayBundle,
    owner_key: str,
) -> tuple[EscapeHatchRef, ...]:
    """Fetch recorded Rung-2 escape hatches attached to `owner_key`."""
    edges = bundle.edges
    rows = await pool.all(
        with_(
            edges,
            query=(
                select(edges)
                .columns(
                    edges[SymbolEdge.target_key],
                    edges[SymbolEdge.detail],
                    edges[SymbolEdge.line],
                )
                .where(
                    (edges[SymbolEdge.source_key] == owner_key)
                    & (edges[SymbolEdge.edge_kind_type_id] == EdgeKindType.USES_ESCAPE_HATCH)
                )
            ),
        )
    )
    items = [
        EscapeHatchRef(target_key=str(r[0]), detail=str(r[1]), line=int(str(r[2]))) for r in rows
    ]
    items.sort(key=lambda h: (h.line, h.target_key, h.detail))
    return tuple(items)


async def fetch_file_outline(
    pool: Pool,
    bundle: OverlayBundle,
    file_path: str,
) -> tuple[tuple[SymbolMatch, ...], frozendict[str, int]]:
    """Fetch all non-FILE symbols in `file_path` plus their incoming caller counts."""
    nodes = bundle.nodes
    node_exprs = tuple(nodes[col] for col in NODE_COLS)
    rows = await pool.all(
        with_(
            nodes,
            query=(
                select(nodes)
                .columns(*node_exprs)
                .where(
                    (nodes[SymbolNode.file_path] == file_path)
                    & (nodes[SymbolNode.node_kind_type_id] != NodeKindType.FILE)
                )
            ),
        )
    )
    members = [row_to_symbol_match(r) for r in rows]
    members.sort(key=lambda s: (s.start_line, s.name))
    if not members:
        return (), frozendict()
    member_keys = tuple(m.symbol_key for m in members)
    edges = bundle.edges
    cnt_rows = await pool.all(
        with_(
            edges,
            query=(
                select(edges)
                .columns(edges[SymbolEdge.target_key], count())
                .where(
                    edges[SymbolEdge.target_key].in_any(member_keys)
                    & edges[SymbolEdge.edge_kind_type_id].in_any(NEIGHBORHOOD_EDGE_IDS)
                )
                .group_by(edges[SymbolEdge.target_key])
            ),
        )
    )
    counts = frozendict({str(r[0]): int(str(r[1])) for r in cnt_rows})
    return tuple(members), counts


async def load_detail_body(
    pool: Pool,
    bundle: OverlayBundle,
    target: SymbolMatch,
    *,
    is_container: bool,
    snippet_spec: SnippetSpec,
) -> tuple[str, tuple[SymbolMatch, ...], frozendict[str, int]]:
    """Load file outline, container members, and/or verbatim source snippet for `target`."""
    if target.kind == NodeKindType.FILE.name:
        members, counts = await fetch_file_outline(pool, bundle, target.file_path)
        return "", members, counts
    members = tuple(await fetch_members(pool, bundle, target.symbol_key)) if is_container else ()
    if is_container and not should_include_container_snippet(target):
        return "", members, frozendict()
    sources = await fetch_file_sources(pool, bundle, (target.file_path,))
    snippet = format_snippet(
        sources.get(target.file_path, ""),
        target.start_line,
        target.end_line,
        max_lines=snippet_spec.max_lines,
        pad_short=snippet_spec.pad_short,
    )
    return snippet, members, frozendict()
