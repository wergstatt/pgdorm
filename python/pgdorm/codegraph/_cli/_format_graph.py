"""Impact, affected-diff, and cross-layer trace formatters for `pgdorm.codegraph._cli`."""

from collections.abc import Sequence

from pgdorm.codegraph._cli._format import Surface, _group_callers, _search_hint, truncate_output
from pgdorm.codegraph._query import AffectedResult, ImpactResult, SymbolMatch, TraceResult

_SECTION_CAP = 20
_DOC_SECTION_CAP = 15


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
    """Format transitive impact result for CLI or MCP."""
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
    """Format affected-files / diff report with changed symbols, dead checks, and commands."""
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
    changed_sym_lines = [
        f"{s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}-{s.end_line}`"
        for s in result.changed_symbols
    ]
    dead_lines = [
        f"{s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}` — 0 callers"
        for s in result.unreferenced_changed
    ]
    _append_section(lines, "Changed Symbols", changed_sym_lines)
    _append_section(lines, "Unreferenced Symbols (potential dead code)", dead_lines)
    _append_section(lines, "Rust Crates", result.rust_crates)
    _append_symbol_section(lines, "FFI Hops", result.ffi_hops)
    _append_section(lines, "Unit Tests", result.unit_tests)
    _append_section(lines, "Integration Tests", result.integration_tests)
    _append_symbol_section(lines, "Affected Docs", result.affected_docs)
    _append_section(lines, "Python Files", result.python_files)
    _append_section(lines, "Suggested Inner-Loop Commands", result.suggested_commands)
    return truncate_output("\n".join(lines))


def format_trace(
    result: TraceResult,
    *,
    source: str,
    target: str,
    surface: Surface = "cli",
) -> str:
    """Format shortest cross-layer trace path for CLI or MCP."""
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
