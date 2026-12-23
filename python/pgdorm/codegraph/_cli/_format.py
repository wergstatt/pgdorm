"""Token-lean response formatting, file grouping, pagination, and truncation."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

from pgdorm.codegraph._query import (
    GraphStatus,
    NeighborGroup,
    NodeDetail,
    SymbolMatch,
    extract_callsite_snippet,
    format_callsite_lines,
    format_health_badges,
    group_neighbors,
    neighbor_label,
    partition_neighbors,
)
from pgdorm.codegraph._schema import EdgeKindType, NodeKindType
from pgdorm.codegraph._sync import SyncStats

MAX_OUTPUT_LENGTH = 15_000
Surface = Literal["cli", "mcp"]


def _search_hint(surface: Surface) -> str:
    return "pgdorm-codegraph query" if surface == "cli" else "pgdorm_cg_search"


def _missing_repo_hint(surface: Surface) -> str:
    if surface == "cli":
        return "Run `pgdorm-codegraph sync` to populate the code graph."
    return "Sync the repository before querying with `pgdorm_cg_search`."


def truncate_output(text: str, *, max_length: int = MAX_OUTPUT_LENGTH) -> str:
    """Truncate cleanly on the last newline past 80% of `max_length`."""
    if len(text) <= max_length:
        return text
    cutoff = text.rfind("\n", int(max_length * 0.8), max_length)
    if cutoff == -1:
        cutoff = max_length
    return f"{text[:cutoff]}\n\n... (output truncated)"


def format_pagination_footer(
    shown: int,
    total: int,
    noun: str,
    *,
    offset: int = 0,
) -> str:
    if offset + shown >= total and offset == 0:
        return ""
    if offset == 0:
        return f"Showing {shown} of {total} {noun}; pass limit/offset to paginate."
    start = offset + 1 if shown > 0 else offset
    end = offset + shown
    return f"Showing {start}-{end} of {total} {noun}; pass limit/offset to paginate."


def _format_caller_entry(grp: NeighborGroup) -> str:
    sym = grp.symbol
    label = neighbor_label(sym)
    cs = format_callsite_lines(grp.lines)
    edge = f" [{sym.edge_kind}]" if sym.edge_kind else ""
    loc = f" {cs}" if cs else ""
    return f"{label}{loc}{edge}"


def _group_callers_with_snippets(
    items: Sequence[SymbolMatch], sources: Mapping[str, str]
) -> list[str]:
    lines: list[str] = []
    for grp in group_neighbors(items):
        sym = grp.symbol
        lines.append(f"- {sym.file_path}: {_format_caller_entry(grp)}")
        src = sources.get(sym.file_path, "")
        if src and grp.lines:
            snippet = extract_callsite_snippet(src, grp.lines[0])
            if snippet:
                lines.append(snippet)
    return lines


def _group_callers(
    items: Sequence[SymbolMatch],
    *,
    sources: Mapping[str, str] | None = None,
) -> list[str]:
    if sources:
        return _group_callers_with_snippets(items, sources)
    by_file: dict[str, list[str]] = defaultdict(list)
    file_order: list[str] = []
    for grp in group_neighbors(items):
        path = grp.symbol.file_path
        if path not in by_file:
            file_order.append(path)
        by_file[path].append(_format_caller_entry(grp))
    return [f"- {path}: {', '.join(by_file[path])}" for path in file_order]


def _group_callees(
    items: Sequence[SymbolMatch],
    *,
    sources: Mapping[str, str] | None = None,
) -> list[str]:
    lines: list[str] = []
    seen_snips: set[tuple[str, int]] = set()
    for grp in group_neighbors(items):
        sym = grp.symbol
        label = neighbor_label(sym)
        edge = f" [{sym.edge_kind}]" if sym.edge_kind else ""
        cs = format_callsite_lines(grp.lines)
        called = f" (called {cs})" if cs else ""
        lines.append(f"- {label}{edge} -> {sym.file_path}:{sym.start_line}-{sym.end_line}{called}")
        snip_key = (sym.file_path, sym.start_line)
        if sources and snip_key not in seen_snips and (src := sources.get(sym.file_path, "")):
            snippet = extract_callsite_snippet(src, sym.start_line)
            if snippet:
                seen_snips.add(snip_key)
                lines.append(snippet)
    return lines


def _group_by_file(items: Sequence[SymbolMatch]) -> list[str]:
    return _group_callers(items)


def format_sync_stats(stats: SyncStats, *, repo_key: str) -> str:
    mode = "base" if stats.is_base else "overlay"
    return (
        f"Synced {repo_key} ({stats.workspace}, {mode}): "
        f"upserted={stats.files_upserted} tombstoned={stats.files_tombstoned} "
        f"deleted={stats.files_deleted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )


def format_status(status: GraphStatus, *, surface: Surface = "cli") -> str:
    if not status.indexed:
        return (
            f"Repository {status.repo_key!r} (workspace {status.workspace!r}) is not indexed yet. "
            f"{_missing_repo_hint(surface)}"
        )
    if status.fallback_to_base:
        role = "uninitialized overlay; reading base 'main'"
    elif status.is_base:
        role = "base"
    else:
        role = "overlay"
    lines = [
        f"repo: {status.repo_key} ({status.root_path})",
        f"workspace: {status.workspace} ({role})",
        f"files: {status.file_count} "
        f"(overlay={status.overlay_file_count}, tombstones={status.tombstone_count})",
        f"nodes: {status.node_count}",
        f"edges: {status.edge_count}",
    ]
    return "\n".join(lines)


def _format_match_lines(items: Sequence[SymbolMatch]) -> list[str]:
    names = [m.name for m in items]
    if len(names) != len(set(names)):
        return _group_by_file(items)
    lines: list[str] = []
    for m in items:
        loc = m.line or m.start_line
        sig = f" — `{m.signature}`" if m.signature else ""
        edge = f" [{m.edge_kind}]" if m.edge_kind else ""
        lines.append(f"- {m.qualified_name} ({m.kind}){edge} `{m.file_path}:{loc}`{sig}")
    return lines


def format_symbol_list(
    items: Sequence[SymbolMatch],
    total: int,
    *,
    header: str,
    noun: str = "matches",
    offset: int = 0,
    empty_hint: str = "",
    sources: Mapping[str, str] | None = None,
) -> str:
    if total == 0:
        return empty_hint or f"{header}: no {noun} found."
    lines = [header]
    if noun == "callers":
        lines.extend(_group_callers(items, sources=sources))
        shown = len(group_neighbors(items))
    elif noun == "callees":
        lines.extend(_group_callees(items, sources=sources))
        shown = len(group_neighbors(items))
    else:
        lines.extend(_format_match_lines(items))
        shown = len(items)
    footer = format_pagination_footer(shown, total, noun, offset=offset)
    if footer:
        lines.append("")
        lines.append(footer)
    return truncate_output("\n".join(lines))


def _append_node_telemetry(lines: list[str], detail: NodeDetail) -> None:
    health = format_health_badges(
        detail.symbol, sql_shapes=detail.sql_shapes, escape_hatches=detail.escape_hatches
    )
    if health:
        lines.append(f"health: {health}")
    if detail.sql_shapes:
        lines.append("")
        lines.append(f"## SQL Shapes ({len(detail.sql_shapes)})")
        for sh in detail.sql_shapes:
            lines.append(
                f"- {sh.name} ({sh.metadata.covered_branches}/{sh.metadata.total_branches} "
                f"branches, {sh.metadata.executions} execs)"
            )
    if detail.escape_hatches:
        lines.append("")
        lines.append(f"## Escape Hatches ({len(detail.escape_hatches)})")
        for h in detail.escape_hatches:
            lines.append(f"- {h.target_key} @L{h.line}: {h.detail}")


def _format_outline_member(m: SymbolMatch, counts: Mapping[str, int]) -> str:
    sig = f" `{m.signature}`" if m.signature and m.kind != NodeKindType.DOC_SECTION.name else ""
    badges: list[str] = []
    if m.cognitive_complexity is not None:
        badges.append(f"c={m.cognitive_complexity}")
    if (refs := counts.get(m.symbol_key, 0)) > 0:
        badges.append(f"callers={refs}")
    badge_str = f" [{' '.join(badges)}]" if badges else ""
    return f"- L{m.start_line}-{m.end_line} {m.name} ({m.kind}){badge_str}{sig}"


def _append_partitioned_callers(lines: list[str], callers: Sequence[SymbolMatch]) -> None:
    code_c, test_c, doc_c = partition_neighbors(callers)
    for title, bucket in (
        ("Code Callers", code_c),
        ("Test Callers", test_c),
        ("Doc References", doc_c),
    ):
        if not bucket:
            continue
        grouped = _group_callers(bucket)
        lines.append("")
        lines.append(f"## {title} ({len(group_neighbors(bucket))})")
        lines.extend(grouped)


def _format_member_line(member: SymbolMatch, *, is_file: bool, counts: Mapping[str, int]) -> str:
    if is_file:
        return _format_outline_member(member, counts)
    sig = f" `{member.signature}`" if member.signature else ""
    return f"- {member.name} ({member.kind}) :{member.start_line}{sig}"


def _append_detail_body(lines: list[str], detail: NodeDetail) -> None:
    if detail.snippet:
        lines.extend(["", "```", detail.snippet, "```"])
        return
    if not (detail.is_container and detail.members):
        return
    is_file = detail.symbol.kind == NodeKindType.FILE.name
    heading = "Outline" if is_file else "Members"
    lines.extend(["", f"## {heading} ({len(detail.members)})"])
    lines.extend(
        _format_member_line(m, is_file=is_file, counts=detail.member_caller_counts)
        for m in detail.members
    )


def _append_detail_neighbors(lines: list[str], detail: NodeDetail) -> None:
    ffi_peers = [
        n for n in (*detail.callers, *detail.callees) if n.edge_kind == EdgeKindType.FFI_BINDS.name
    ]
    if ffi_peers:
        lines.extend(["", f"## FFI Bindings ({len(group_neighbors(ffi_peers))})"])
        lines.extend(_group_callees(ffi_peers))
    if detail.callers:
        _append_partitioned_callers(lines, detail.callers)
    if detail.callees:
        callee_lines = _group_callees(detail.callees)
        lines.extend(["", f"## Callees ({len(callee_lines)})"])
        lines.extend(callee_lines)


def format_node_detail(
    detail: NodeDetail | None,
    *,
    symbol: str,
    repo_key: str,
    surface: Surface = "cli",
) -> str:
    if detail is None:
        return (
            f"Symbol {symbol!r} not found in {repo_key!r}. "
            f"Try `{_search_hint(surface)}` with a shorter name."
        )
    s = detail.symbol
    lines = [
        f"# {s.qualified_name} ({s.kind}, {s.language})",
        f"location: `{s.file_path}:{s.start_line}-{s.end_line}`",
    ]
    if s.signature:
        lines.append(f"signature: `{s.signature}`")
    if detail.also_matched:
        alts = ", ".join(
            f"`{m.qualified_name}` ({m.file_path}:{m.start_line})" for m in detail.also_matched
        )
        lines.append(f"also matched: {alts}")
    _append_node_telemetry(lines, detail)
    _append_detail_body(lines, detail)
    _append_detail_neighbors(lines, detail)
    return truncate_output("\n".join(lines))
