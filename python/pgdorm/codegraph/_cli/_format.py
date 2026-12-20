"""Token-lean response formatting, file grouping, pagination, and truncation."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from pgdorm.codegraph._query import (
    AffectedResult,
    GraphStatus,
    ImpactResult,
    NodeDetail,
    SymbolMatch,
    TraceResult,
    format_callsite_lines,
    format_health_badges,
    group_neighbors,
    neighbor_label,
)
from pgdorm.codegraph._sync import SyncStats

MAX_OUTPUT_LENGTH = 15_000
_SECTION_CAP = 20
_DOC_SECTION_CAP = 15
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


def _group_callers(items: Sequence[SymbolMatch]) -> list[str]:
    by_file: dict[str, list[str]] = defaultdict(list)
    for grp in group_neighbors(items):
        sym = grp.symbol
        label = neighbor_label(sym)
        cs = format_callsite_lines(grp.lines)
        edge = f" [{sym.edge_kind}]" if sym.edge_kind else ""
        loc = f" {cs}" if cs else ""
        by_file[sym.file_path].append(f"{label}{loc}{edge}")
    return [f"- {path}: {', '.join(by_file[path])}" for path in sorted(by_file)]


def _group_callees(items: Sequence[SymbolMatch]) -> list[str]:
    lines: list[str] = []
    for grp in group_neighbors(items):
        sym = grp.symbol
        label = neighbor_label(sym)
        edge = f" [{sym.edge_kind}]" if sym.edge_kind else ""
        cs = format_callsite_lines(grp.lines)
        called = f" (called {cs})" if cs else ""
        lines.append(f"- {label}{edge} -> {sym.file_path}:{sym.start_line}-{sym.end_line}{called}")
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
) -> str:
    if total == 0:
        return empty_hint or f"{header}: no {noun} found."
    lines = [header]
    if noun == "callers":
        lines.extend(_group_callers(items))
    elif noun == "callees":
        lines.extend(_group_callees(items))
    else:
        lines.extend(_format_match_lines(items))
    footer = format_pagination_footer(len(items), total, noun, offset=offset)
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
    _append_node_telemetry(lines, detail)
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
        caller_lines = _group_callers(detail.callers)
        lines.append("")
        lines.append(f"## Callers ({len(group_neighbors(detail.callers))})")
        lines.extend(caller_lines)
    if detail.callees:
        callee_lines = _group_callees(detail.callees)
        lines.append("")
        lines.append(f"## Callees ({len(callee_lines)})")
        lines.extend(callee_lines)
    return truncate_output("\n".join(lines))


def _append_section(
    lines: list[str],
    title: str,
    values: Sequence[str],
    *,
    cap: int = _SECTION_CAP,
) -> None:
    if not values:
        return
    lines.append(f"## {title} ({len(values)})")
    for val in values[:cap]:
        lines.append(f"- {val}")
    extra = len(values) - cap
    if extra > 0:
        lines.append(f"- ... (+{extra} more)")


def _append_symbol_section(
    lines: list[str],
    title: str,
    items: Sequence[SymbolMatch],
    *,
    cap: int = _DOC_SECTION_CAP,
) -> None:
    if not items:
        return
    grouped = _group_callers(items)
    lines.append(f"## {title} ({len(items)})")
    lines.extend(grouped[:cap])
    extra = len(grouped) - cap
    if extra > 0:
        lines.append(f"- ... (+{extra} more)")


def _summary_counts_line(
    *,
    crates: int,
    ffi: int,
    unit: int,
    integration: int,
    docs: int,
    py: int,
    hub_damped: Sequence[str],
) -> str:
    base = f"crates={crates} ffi={ffi} unit={unit} integration={integration} docs={docs} py={py}"
    if hub_damped:
        return f"summary: {base} hub_damped={','.join(hub_damped)}"
    return f"summary: {base}"


def format_impact(
    result: ImpactResult,
    *,
    symbol: str,
    surface: Surface = "cli",
) -> str:
    if not result.focal_symbols:
        return f"Symbol {symbol!r} not found for impact analysis. Try `{_search_hint(surface)}`."
    focal_desc = ", ".join(f"{s.qualified_name} ({s.file_path})" for s in result.focal_symbols[:5])
    hot = [
        f"{s.qualified_name} (hotspot={s.hotspot_score}, complexity={s.cognitive_complexity})"
        for s in result.impacted
        if s.hotspot_score is not None and s.hotspot_score > 0
    ]
    lines = [
        f"# Impact of {symbol} (max_depth={result.max_depth})",
        _summary_counts_line(
            crates=len(result.rust_crates),
            ffi=len(result.ffi_hops),
            unit=len(result.unit_tests),
            integration=len(result.integration_tests),
            docs=len(result.affected_docs),
            py=len(result.python_files),
            hub_damped=result.hub_damped,
        ),
        f"focal: {focal_desc}",
        f"total impacted symbols: {len(result.impacted)}",
    ]
    _append_section(lines, "Hotspots", hot)
    _append_section(lines, "Rust Crates", result.rust_crates)
    _append_section(lines, "Rust Files", result.rust_files)
    _append_symbol_section(lines, "FFI Hops", result.ffi_hops)
    _append_section(lines, "Unit Tests", result.unit_tests)
    _append_section(lines, "Integration Tests", result.integration_tests)
    _append_symbol_section(lines, "Affected Docs", result.affected_docs)
    _append_section(lines, "Python Files", result.python_files)
    return truncate_output("\n".join(lines))


def format_affected(result: AffectedResult) -> str:
    lines = [
        f"# Affected by {len(result.changed_files)} file(s) (max_depth={result.max_depth})",
        _summary_counts_line(
            crates=len(result.rust_crates),
            ffi=len(result.ffi_hops),
            unit=len(result.unit_tests),
            integration=len(result.integration_tests),
            docs=len(result.affected_docs),
            py=len(result.python_files),
            hub_damped=result.hub_damped,
        ),
        f"changed: {', '.join(result.changed_files) or '(none)'}",
    ]
    _append_section(lines, "Rust Crates", result.rust_crates)
    _append_symbol_section(lines, "FFI Hops", result.ffi_hops)
    _append_section(lines, "Unit Tests", result.unit_tests)
    _append_section(lines, "Integration Tests", result.integration_tests)
    _append_symbol_section(lines, "Affected Docs", result.affected_docs)
    _append_section(lines, "Python Files", result.python_files)
    return truncate_output("\n".join(lines))


def format_trace(
    result: TraceResult,
    *,
    source: str,
    target: str,
    surface: Surface = "cli",
) -> str:
    if result.source is None or result.target is None:
        missing: list[str] = []
        if result.source is None:
            missing.append(repr(source))
        if result.target is None:
            missing.append(repr(target))
        return (
            f"Symbol(s) not found for trace: {', '.join(missing)}. Try `{_search_hint(surface)}`."
        )
    if not result.found:
        return (
            f"No path found from {result.source.qualified_name} to {result.target.qualified_name} "
            f"within max_depth={result.max_depth}."
        )
    hops = max(0, len(result.steps) - 1)
    lines = [
        f"# Trace {result.source.qualified_name} -> {result.target.qualified_name} "
        f"({hops} hop(s), max_depth={result.max_depth})",
    ]
    for step in result.steps:
        s = step.symbol
        loc = f"`{s.file_path}:{s.start_line}-{s.end_line}`"
        if step.depth == 0:
            lines.append(f"  0. {s.qualified_name} ({s.kind}) {loc}")
        else:
            at_line = f" @L{step.line}" if step.line > 0 else ""
            lines.append(
                f"  {step.depth}. --[{step.edge_kind}{at_line}]--> "
                f"{s.qualified_name} ({s.kind}) {loc}"
            )
    return truncate_output("\n".join(lines))
