"""CLI/MCP formatters for impact analysis, changed-file affected reports, and trace paths."""

from collections.abc import Sequence

from pgdorm.codegraph._query import (
    AffectedResult,
    ImpactResult,
    SymbolMatch,
    TraceResult,
)

_MAX_PY_FILES = 20
_MAX_DOCS = 15


def _append_capped_paths(
    lines: list[str],
    heading: str,
    paths: Sequence[str],
    *,
    cap: int,
) -> None:
    if not paths:
        return
    lines.append(f"\n## {heading} ({len(paths)})")
    for p in paths[:cap]:
        lines.append(f"- {p}")
    extra = len(paths) - cap
    if extra > 0:
        lines.append(f"... (+{extra} more)")


def _append_capped_docs(
    lines: list[str],
    docs: Sequence[SymbolMatch],
    *,
    cap: int = _MAX_DOCS,
) -> None:
    if not docs:
        return
    lines.append(f"\n## Affected Docs ({len(docs)})")
    for d in docs[:cap]:
        lines.append(f"- {d.file_path}: {d.name} (L{d.start_line})")
    extra = len(docs) - cap
    if extra > 0:
        lines.append(f"... (+{extra} more)")


def _append_ffi_section(lines: list[str], ffi_hops: Sequence[SymbolMatch]) -> None:
    if not ffi_hops:
        return
    lines.append(f"\n## FFI Hops ({len(ffi_hops)})")
    for h in ffi_hops[:20]:
        lines.append(f"- {h.qualified_name} (`{h.file_path}:{h.start_line}`)")


def _summary_line(
    *,
    crates: int,
    ffi: int,
    unit: int,
    integration: int,
    docs: int,
    py: int,
    hub_damped: Sequence[str] = (),
) -> str:
    base = (
        f"summary: crates={crates} ffi={ffi} unit={unit} "
        f"integration={integration} docs={docs} py={py}"
    )
    if hub_damped:
        return f"{base} hub_damped={','.join(hub_damped)}"
    return base


def format_impact(
    res: ImpactResult,
    *,
    symbol: str,
    surface: str = "cli",
) -> str:
    if not res.focal_symbols:
        hint = (
            "Use `pgdorm_cg_search` to find matching symbols."
            if surface == "mcp"
            else "Run `pgdorm-codegraph query <pattern>` to find matching symbols."
        )
        return f"Symbol {symbol!r} not found. {hint}"

    lines: list[str] = [
        f"# Impact of {symbol} (max_depth={res.max_depth})",
        _summary_line(
            crates=len(res.rust_crates),
            ffi=len(res.ffi_hops),
            unit=len(res.unit_tests),
            integration=len(res.integration_tests),
            docs=len(res.affected_docs),
            py=len(res.python_files),
            hub_damped=res.hub_damped,
        ),
    ]
    _append_capped_paths(lines, "Rust Crates", res.rust_crates, cap=20)
    _append_ffi_section(lines, res.ffi_hops)
    _append_capped_paths(lines, "Unit Tests", res.unit_tests, cap=25)
    _append_capped_paths(lines, "Integration Tests", res.integration_tests, cap=25)
    _append_capped_docs(lines, res.affected_docs)
    _append_capped_paths(lines, "Python Files", res.python_files, cap=_MAX_PY_FILES)
    return "\n".join(lines)


def format_affected(res: AffectedResult) -> str:
    changed_s = ", ".join(res.changed_files) if res.changed_files else "(none)"
    lines: list[str] = [
        f"# Affected Scope (max_depth={res.max_depth})",
        f"changed: {changed_s}",
        _summary_line(
            crates=len(res.rust_crates),
            ffi=len(res.ffi_hops),
            unit=len(res.unit_tests),
            integration=len(res.integration_tests),
            docs=len(res.affected_docs),
            py=len(res.python_files),
            hub_damped=res.hub_damped,
        ),
    ]
    if res.changed_symbols:
        lines.append(f"\n## Changed Symbols ({len(res.changed_symbols)})")
        for s in res.changed_symbols[:25]:
            lines.append(f"- {s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}`")
    if res.unreferenced_changed:
        lines.append(
            f"\n## Unreferenced Symbols (potential dead code) ({len(res.unreferenced_changed)})"
        )
        for s in res.unreferenced_changed[:20]:
            lines.append(f"- {s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}`")
    _append_capped_paths(lines, "Rust Crates", res.rust_crates, cap=20)
    _append_ffi_section(lines, res.ffi_hops)
    _append_capped_paths(lines, "Unit Tests", res.unit_tests, cap=25)
    _append_capped_paths(lines, "Integration Tests", res.integration_tests, cap=25)
    _append_capped_docs(lines, res.affected_docs)
    _append_capped_paths(lines, "Python Files", res.python_files, cap=_MAX_PY_FILES)
    if res.suggested_commands:
        lines.append("\n## Suggested Inner-Loop Commands")
        for cmd in res.suggested_commands:
            lines.append(f"- `{cmd}`")
    return "\n".join(lines)


def format_trace(
    res: TraceResult,
    *,
    source: str,
    target: str,
    surface: str = "cli",
) -> str:
    hint = (
        "Use `pgdorm_cg_search` to locate exact symbols."
        if surface == "mcp"
        else "Run `pgdorm-codegraph query <pattern>` to locate exact symbols."
    )
    if res.source is None and res.target is None:
        return f"Neither {source!r} nor {target!r} was found. {hint}"
    if res.source is None:
        return f"Source symbol {source!r} not found. {hint}"
    if res.target is None:
        return f"Target symbol {target!r} not found. {hint}"
    if not res.found or not res.steps:
        return (
            f"No path found from `{res.source.qualified_name}` to `{res.target.qualified_name}` "
            f"within max_depth={res.max_depth}."
        )
    hops = max(0, len(res.steps) - 1)
    lines: list[str] = [
        f"# Trace: {res.source.qualified_name} -> {res.target.qualified_name} "
        f"({hops} hop(s), max_depth={res.max_depth})"
    ]
    for step in res.steps:
        sym = step.symbol
        if step.edge_kind:
            edge_lbl = f"{step.edge_kind} @L{step.line}" if step.line > 0 else step.edge_kind
            lines.append(
                f"  --[{edge_lbl}]--> {sym.qualified_name} (`{sym.file_path}:{sym.start_line}`)"
            )
        else:
            lines.append(f"  {sym.qualified_name} (`{sym.file_path}:{sym.start_line}`)")
    return "\n".join(lines)
