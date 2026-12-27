"""Core CLI/MCP text formatters for status, sync stats, symbol lists, and node details."""

from collections.abc import Mapping, Sequence

from pgdorm.codegraph._query import (
    GraphStatus,
    GroupedNeighbor,
    NodeDetail,
    SymbolMatch,
    extract_callsite_snippet,
    format_callsite_lines,
    format_health_badges,
    group_neighbors,
    partition_neighbors,
)
from pgdorm.codegraph._sync import SyncStats


def truncate_output(text: str, *, max_length: int = 12000) -> str:
    if len(text) <= max_length:
        return text
    cut = text.rfind("\n", 0, max_length)
    prefix = text[:cut] if cut > 0 else text[:max_length]
    return f"{prefix}\n\n... (output truncated)"


def format_pagination_footer(
    shown: int,
    total: int,
    noun: str,
    *,
    offset: int = 0,
) -> str:
    if offset == 0 and shown >= total:
        return ""
    if offset == 0:
        return f"Showing {shown} of {total} {noun}; pass limit/offset to paginate."
    if shown == 0:
        pos = min(offset, total)
        return f"Showing {pos}-{pos} of {total} {noun}; pass limit/offset to paginate."
    return (
        f"Showing {offset + 1}-{offset + shown} of {total} {noun}; pass limit/offset to paginate."
    )


def format_sync_stats(stats: SyncStats, *, repo_key: str) -> str:
    mode = "base" if stats.is_base else "overlay"
    return (
        f"Synced {repo_key} ({stats.workspace}, {mode}): "
        f"upserted={stats.files_upserted} tombstoned={stats.files_tombstoned} "
        f"deleted={stats.files_deleted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )


def format_status(st: GraphStatus, *, surface: str = "cli") -> str:
    if not st.indexed:
        hint = (
            "Sync the repo first, then retry with pgdorm_cg_search."
            if surface == "mcp"
            else "Run `pgdorm-codegraph sync` to index this repository."
        )
        return f"CodeGraph for repo '{st.repo_key}' is not indexed yet. {hint}"
    if st.is_base:
        ws_label = f"{st.workspace} (base)"
    elif st.fallback_to_base:
        ws_label = f"{st.workspace} (uninitialized overlay; reading base 'main')"
    else:
        ws_label = f"{st.workspace} (overlay)"
    lines = [
        f"repo: {st.repo_key}",
        f"root: {st.root_path}",
        f"workspace: {ws_label}",
        f"files: {st.file_count} | nodes: {st.node_count} | edges: {st.edge_count}",
    ]
    if not st.is_base:
        lines.append(f"overlay_files: {st.overlay_file_count} | tombstones: {st.tombstone_count}")
    return "\n".join(lines)


def _format_callee_line(g: GroupedNeighbor) -> str:
    sym = g.symbol
    ek = f" [{','.join(g.edge_kinds)}]" if g.edge_kinds else ""
    line_s = format_callsite_lines(g.lines)
    called = f" (called {line_s})" if line_s else ""
    return f"- {sym.name}{ek} -> {sym.file_path}:{sym.start_line}-{sym.end_line}{called}"


def _format_caller_entry(g: GroupedNeighbor) -> str:
    sym = g.symbol
    parts = ["<module>" if sym.kind == "FILE" else sym.name]
    if line_s := format_callsite_lines(g.lines):
        parts.append(line_s)
    if g.edge_kinds:
        parts.append(f"[{','.join(g.edge_kinds)}]")
    return " ".join(parts)


def _append_caller_lines(
    lines: list[str],
    grouped: Sequence[GroupedNeighbor],
    sources: Mapping[str, str] | None,
) -> None:
    if sources is not None:
        for g in grouped:
            lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")
            src = sources.get(g.symbol.file_path, "")
            if src and g.lines and (snip := extract_callsite_snippet(src, g.lines[0])):
                lines.append(snip)
        return
    by_file: dict[str, list[GroupedNeighbor]] = {}
    for g in grouped:
        by_file.setdefault(g.symbol.file_path, []).append(g)
    for fp, entries in by_file.items():
        lines.append(f"- {fp}: {', '.join(_format_caller_entry(g) for g in entries)}")


def _append_callee_lines(
    lines: list[str],
    grouped: Sequence[GroupedNeighbor],
    sources: Mapping[str, str] | None,
) -> None:
    emitted_snips: set[tuple[str, int]] = set()
    for g in grouped:
        lines.append(_format_callee_line(g))
        if sources is None:
            continue
        src = sources.get(g.symbol.file_path, "")
        key = (g.symbol.file_path, g.symbol.start_line)
        if (
            src
            and key not in emitted_snips
            and (snip := extract_callsite_snippet(src, g.symbol.start_line))
        ):
            emitted_snips.add(key)
            lines.append(snip)


def _append_match_lines(lines: list[str], items: Sequence[SymbolMatch]) -> int:
    name_counts: dict[str, int] = {}
    for item in items:
        name_counts[item.name] = name_counts.get(item.name, 0) + 1
    if any(c > 1 for c in name_counts.values()):
        grouped = group_neighbors(items)
        for g in grouped:
            lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")
        return len(grouped)
    for item in items:
        ek = f" [{item.edge_kind}]" if item.edge_kind else ""
        ln = item.line or item.start_line
        lines.append(f"- {item.qualified_name} ({item.kind}){ek} `{item.file_path}:{ln}`")
    return len(items)


def format_symbol_list(
    items: Sequence[SymbolMatch],
    total: int,
    *,
    header: str,
    noun: str = "matches",
    offset: int = 0,
    sources: Mapping[str, str] | None = None,
) -> str:
    if not items:
        return f"{header}\n(no matches found)"
    lines: list[str] = [header]
    if noun == "callees":
        grouped = group_neighbors(items)
        _append_callee_lines(lines, grouped, sources)
        shown = len(grouped)
    elif noun == "callers":
        grouped = group_neighbors(items)
        _append_caller_lines(lines, grouped, sources)
        shown = len(grouped)
    else:
        shown = _append_match_lines(lines, items)
    if footer := format_pagination_footer(shown, total, noun, offset=offset):
        lines.append(footer)
    return "\n".join(lines)


def _format_file_outline(detail: NodeDetail, lines: list[str]) -> None:
    lines.append(f"\n## Outline ({len(detail.members)})")
    for m in detail.members:
        badges: list[str] = []
        if m.cognitive_complexity is not None:
            badges.append(f"c={m.cognitive_complexity}")
        if (cnt := detail.member_caller_counts.get(m.symbol_key, 0)) > 0:
            badges.append(f"callers={cnt}")
        badge_s = f" [{' '.join(badges)}]" if badges else ""
        sig_s = f" — `{m.signature}`" if (m.signature and m.kind != "DOC_SECTION") else ""
        lines.append(f"- L{m.start_line}-{m.end_line} {m.name} ({m.kind}){badge_s}{sig_s}")


def _append_node_extras(detail: NodeDetail, lines: list[str]) -> None:
    if detail.sql_shapes:
        lines.append(f"\n## SQL Shapes ({len(detail.sql_shapes)})")
        for shape in detail.sql_shapes[:20]:
            lines.append(f"- {shape.name} ({shape.signature}, execs={shape.metadata.executions})")
    if detail.escape_hatches:
        lines.append(f"\n## Escape Hatches ({len(detail.escape_hatches)})")
        for hatch in detail.escape_hatches[:20]:
            reason = f" — {hatch.detail}" if hatch.detail else ""
            lines.append(f"- {hatch.target_key} @L{hatch.line}{reason}")


def _append_caller_bucket(lines: list[str], heading: str, bucket: Sequence[SymbolMatch]) -> None:
    if not bucket:
        return
    grouped = group_neighbors(bucket)
    lines.append(f"\n## {heading} ({len(grouped)})")
    for g in grouped[:20]:
        lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")


def _append_node_neighbors(detail: NodeDetail, lines: list[str]) -> None:
    ffi_peers = [c for c in detail.callers if c.edge_kind == "FFI_BINDS"]
    if ffi_peers:
        lines.append(f"\n## FFI Bindings ({len(ffi_peers)})")
        for f in ffi_peers[:20]:
            lines.append(f"- {f.qualified_name} (`{f.file_path}:{f.start_line}`)")
    if detail.callers:
        code_c, test_c, doc_c = partition_neighbors(detail.callers)
        _append_caller_bucket(lines, "Code Callers", code_c)
        _append_caller_bucket(lines, "Test Callers", test_c)
        _append_caller_bucket(lines, "Doc References", doc_c)
    if detail.callees:
        grouped_ce = group_neighbors(detail.callees)
        lines.append(f"\n## Callees ({len(grouped_ce)})")
        for g in grouped_ce[:20]:
            lines.append(_format_callee_line(g))


def format_node_detail(
    detail: NodeDetail | None,
    *,
    symbol: str,
    repo_key: str,
    surface: str = "cli",
) -> str:
    if detail is None:
        hint = (
            "Use `pgdorm_cg_search` to discover exact symbol names."
            if surface == "mcp"
            else "Run `pgdorm-codegraph query <pattern>` to discover exact symbol names."
        )
        return f"Symbol {symbol!r} not found in repo '{repo_key}'. {hint}"
    sym = detail.symbol
    lines: list[str] = [
        f"# {sym.qualified_name} ({sym.kind})",
        f"location: `{sym.file_path}:{sym.start_line}-{sym.end_line}`",
    ]
    if sym.signature:
        lines.append(f"sig: `{sym.signature}`")
    if health := format_health_badges(
        sym, sql_shapes=detail.sql_shapes, escape_hatches=detail.escape_hatches
    ):
        lines.append(f"health: {health}")
    if detail.also_matched:
        alts = ", ".join(
            f"`{m.qualified_name}` ({m.file_path}:{m.start_line})" for m in detail.also_matched[:5]
        )
        lines.append(f"also matched: {alts}")
    if detail.snippet:
        lines.append(f"\n```\n{detail.snippet}\n```")
    if sym.kind == "FILE" and detail.members:
        _format_file_outline(detail, lines)
    elif detail.members:
        lines.append(f"\n## Members ({len(detail.members)})")
        for m in detail.members[:40]:
            sig_s = f": `{m.signature}`" if m.signature else ""
            lines.append(f"- {m.name} ({m.kind}) L{m.start_line}{sig_s}")
    _append_node_extras(detail, lines)
    _append_node_neighbors(detail, lines)
    return "\n".join(lines)
