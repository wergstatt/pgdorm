"""Token-lean response formatting, file grouping, pagination, and truncation."""

from collections import defaultdict
from collections.abc import Sequence

from pgdorm.codegraph._query import (
    AffectedResult,
    GraphStatus,
    ImpactResult,
    NodeDetail,
    SymbolMatch,
)
from pgdorm.codegraph._sync import SyncStats

MAX_OUTPUT_LENGTH = 15_000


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


def _group_by_file(items: Sequence[SymbolMatch]) -> list[str]:
    grouped: dict[str, list[SymbolMatch]] = defaultdict(list)
    for item in items:
        grouped[item.file_path].append(item)
    lines: list[str] = []
    for path in sorted(grouped):
        entries = ", ".join(
            f"{m.name}:{m.line or m.start_line}" + (f" [{m.edge_kind}]" if m.edge_kind else "")
            for m in grouped[path]
        )
        lines.append(f"- {path}: {entries}")
    return lines


def format_sync_stats(stats: SyncStats, *, repo_key: str) -> str:
    mode = "base" if stats.is_base else "overlay"
    return (
        f"Synced {repo_key} ({stats.workspace}, {mode}): "
        f"upserted={stats.files_upserted} tombstoned={stats.files_tombstoned} "
        f"deleted={stats.files_deleted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )


def format_status(status: GraphStatus) -> str:
    if not status.indexed:
        return (
            f"Repository {status.repo_key!r} (workspace {status.workspace!r}) is not indexed yet. "
            "Run `pgdorm-codegraph sync` to populate the code graph."
        )
    role = "base" if status.is_base else "overlay"
    lines = [
        f"repo: {status.repo_key} ({status.root_path})",
        f"workspace: {status.workspace} ({role})",
        f"files: {status.file_count} "
        f"(overlay={status.overlay_file_count}, tombstones={status.tombstone_count})",
        f"nodes: {status.node_count}",
        f"edges: {status.edge_count}",
    ]
    return "\n".join(lines)


def format_symbol_list(
    items: Sequence[SymbolMatch],
    total: int,
    *,
    header: str,
    noun: str = "matches",
    offset: int = 0,
    empty_hint: str = "",
) -> str:
    if total == 0:
        return empty_hint or f"{header}: no {noun} found."
    # Group ambiguous definitions by distinct path when names collide.
    names = [m.name for m in items]
    has_dupes = len(names) != len(set(names))
    lines = [header]
    if has_dupes:
        lines.extend(_group_by_file(items))
    else:
        for m in items:
            loc = m.line or m.start_line
            sig = f" — `{m.signature}`" if m.signature else ""
            edge = f" [{m.edge_kind}]" if m.edge_kind else ""
            lines.append(f"- {m.qualified_name} ({m.kind}){edge} `{m.file_path}:{loc}`{sig}")
    footer = format_pagination_footer(len(items), total, noun, offset=offset)
    if footer:
        lines.append("")
        lines.append(footer)
    return truncate_output("\n".join(lines))


def format_node_detail(detail: NodeDetail | None, *, symbol: str, repo_key: str) -> str:
    if detail is None:
        return (
            f"Symbol {symbol!r} not found in {repo_key!r}. "
            "Try `pgdorm_cg_search` with a shorter name or run `pgdorm-codegraph sync`."
        )
    s = detail.symbol
    lines = [
        f"# {s.qualified_name} ({s.kind}, {s.language})",
        f"location: `{s.file_path}:{s.start_line}-{s.end_line}`",
    ]
    if s.signature:
        lines.append(f"signature: `{s.signature}`")
    if detail.is_container and detail.members:
        lines.append("")
        lines.append(f"## Members ({len(detail.members)})")
        for m in detail.members:
            sig = f" `{m.signature}`" if m.signature else ""
            lines.append(f"- {m.name} ({m.kind}) :{m.start_line}{sig}")
    elif detail.snippet:
        lines.append("")
        lines.append("```")
        lines.append(detail.snippet)
        lines.append("```")
    if detail.callers:
        lines.append("")
        lines.append(f"## Callers ({len(detail.callers)})")
        lines.extend(_group_by_file(detail.callers))
    if detail.callees:
        lines.append("")
        lines.append(f"## Callees ({len(detail.callees)})")
        lines.extend(_group_by_file(detail.callees))
    return truncate_output("\n".join(lines))


def _append_section(lines: list[str], title: str, values: Sequence[str]) -> None:
    if not values:
        return
    lines.append(f"## {title} ({len(values)})")
    for val in values:
        lines.append(f"- {val}")


def _append_symbol_section(lines: list[str], title: str, items: Sequence[SymbolMatch]) -> None:
    if not items:
        return
    lines.append(f"## {title} ({len(items)})")
    lines.extend(_group_by_file(items))


def format_impact(result: ImpactResult, *, symbol: str) -> str:
    if not result.focal_symbols:
        return (
            f"Symbol {symbol!r} not found for impact analysis. "
            "Try `pgdorm_cg_search` or run `pgdorm-codegraph sync`."
        )
    focal_desc = ", ".join(f"{s.qualified_name} ({s.file_path})" for s in result.focal_symbols[:5])
    lines = [
        f"# Impact of {symbol} (max_depth={result.max_depth})",
        f"focal: {focal_desc}",
        f"total impacted symbols: {len(result.impacted)}",
    ]
    _append_section(lines, "Rust Crates", result.rust_crates)
    _append_section(lines, "Rust Files", result.rust_files)
    _append_symbol_section(lines, "FFI Hops", result.ffi_hops)
    _append_section(lines, "Python Files", result.python_files)
    _append_section(lines, "Unit Tests", result.unit_tests)
    _append_section(lines, "Integration Tests", result.integration_tests)
    _append_symbol_section(lines, "Affected Docs", result.affected_docs)
    return truncate_output("\n".join(lines))


def format_affected(result: AffectedResult) -> str:
    lines = [
        f"# Affected by {len(result.changed_files)} file(s) (max_depth={result.max_depth})",
        f"changed: {', '.join(result.changed_files) or '(none)'}",
    ]
    _append_section(lines, "Rust Crates", result.rust_crates)
    _append_symbol_section(lines, "FFI Hops", result.ffi_hops)
    _append_section(lines, "Python Files", result.python_files)
    _append_section(lines, "Unit Tests", result.unit_tests)
    _append_section(lines, "Integration Tests", result.integration_tests)
    _append_symbol_section(lines, "Affected Docs", result.affected_docs)
    return truncate_output("\n".join(lines))
