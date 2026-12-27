"""Explore block, health badge, and neighbor grouping formatters for `_query`."""

from collections.abc import Sequence

from pgdorm.codegraph._query._models import (
    EscapeHatchRef,
    GroupedNeighbor,
    NodeDetail,
    SymbolMatch,
    file_priority_rank,
    partition_neighbors,
)

_MAX_INLINE_LINES = 5


def group_neighbors(items: Sequence[SymbolMatch]) -> list[GroupedNeighbor]:
    by_key: dict[str, tuple[SymbolMatch, list[int], list[str]]] = {}
    for item in items:
        entry = by_key.get(item.symbol_key)
        if entry is None:
            by_key[item.symbol_key] = (
                item,
                [item.line] if item.line > 0 else [],
                [item.edge_kind] if item.edge_kind else [],
            )
            continue
        _, lines, ekinds = entry
        if item.line > 0 and item.line not in lines:
            lines.append(item.line)
        if item.edge_kind and item.edge_kind not in ekinds:
            ekinds.append(item.edge_kind)
    grouped = [
        GroupedNeighbor(symbol=sym, lines=tuple(sorted(lines)), edge_kinds=tuple(ekinds))
        for sym, lines, ekinds in by_key.values()
    ]
    grouped.sort(
        key=lambda g: (
            file_priority_rank(g.symbol.file_path),
            g.symbol.file_path,
            g.symbol.start_line,
            g.symbol.name,
        )
    )
    return grouped


def format_callsite_lines(lines: Sequence[int]) -> str:
    valid = sorted({ln for ln in lines if ln > 0})
    if not valid:
        return ""
    head = ",".join(f"L{ln}" for ln in valid[:_MAX_INLINE_LINES])
    extra = len(valid) - _MAX_INLINE_LINES
    return f"@{head},+{extra}" if extra > 0 else f"@{head}"


def format_health_badges(
    sym: SymbolMatch,
    *,
    sql_shapes: Sequence[SymbolMatch] = (),
    escape_hatches: Sequence[EscapeHatchRef] = (),
) -> str:
    parts: list[str] = []
    if sym.cognitive_complexity is not None:
        parts.append(f"complexity={sym.cognitive_complexity}")
    if sym.param_count is not None:
        parts.append(f"params={sym.param_count}")
    if sym.hotspot_score is not None:
        parts.append(f"hotspot={sym.hotspot_score}")
    if sql_shapes:
        parts.append(f"sql_shapes={len(sql_shapes)}")
    if escape_hatches:
        parts.append(f"escape_hatches={len(escape_hatches)}")
    return " ".join(parts)


def _format_neighbor_ref(g: GroupedNeighbor) -> str:
    sym = g.symbol
    label = "<module>" if sym.kind == "FILE" else sym.name
    line_s = format_callsite_lines(g.lines)
    return f"{label} ({sym.file_path} {line_s})" if line_s else f"{label} ({sym.file_path})"


def _format_callee_ref(g: GroupedNeighbor) -> str:
    sym = g.symbol
    loc = f"{sym.file_path}:{sym.start_line}-{sym.end_line}"
    line_s = format_callsite_lines(g.lines)
    return f"{sym.name} ({loc} called {line_s})" if line_s else f"{sym.name} ({loc})"


def _format_explore_callers(callers: Sequence[SymbolMatch]) -> list[str]:
    lines: list[str] = []
    ffi_peers = [c for c in callers if c.edge_kind == "FFI_BINDS"]
    if ffi_peers:
        ffi_str = ", ".join(f"{c.name} ({c.file_path})" for c in ffi_peers[:5])
        lines.append(f"ffi: {ffi_str}")
    non_ffi = [c for c in callers if c.edge_kind != "FFI_BINDS"]
    if not non_ffi:
        return lines
    code_c, test_c, doc_c = partition_neighbors(non_ffi)
    if code_c:
        shown = ", ".join(_format_neighbor_ref(g) for g in group_neighbors(code_c)[:6])
        suffix = [
            *(f"+{len(group_neighbors(test_c))} tests" for _ in (() if not test_c else (1,))),
            *(f"+{len(group_neighbors(doc_c))} docs" for _ in (() if not doc_c else (1,))),
        ]
        tail = f" [{', '.join(suffix)}]" if suffix else ""
        lines.append(f"callers (code): {shown}{tail}")
    elif test_c:
        shown = ", ".join(_format_neighbor_ref(g) for g in group_neighbors(test_c)[:6])
        tail = f" [+{len(group_neighbors(doc_c))} docs]" if doc_c else ""
        lines.append(f"callers (tests): {shown}{tail}")
    elif doc_c:
        shown = ", ".join(_format_neighbor_ref(g) for g in group_neighbors(doc_c)[:6])
        lines.append(f"callers (docs): {shown}")
    return lines


def format_explore_block(detail: NodeDetail) -> str:
    sym = detail.symbol
    lines: list[str] = [
        f"### {sym.qualified_name} ({sym.kind}) — {sym.file_path}:{sym.start_line}-{sym.end_line}"
    ]
    if sym.signature:
        lines.append(f"sig: `{sym.signature}`")
    health = format_health_badges(
        sym, sql_shapes=detail.sql_shapes, escape_hatches=detail.escape_hatches
    )
    if health:
        lines.append(f"health: {health}")
    if detail.snippet:
        lines.append(f"```\n{detail.snippet}\n```")
    if detail.members:
        names = ", ".join(m.name for m in detail.members[:15])
        extra = f" (+{len(detail.members) - 15})" if len(detail.members) > 15 else ""
        lines.append(f"members: {names}{extra}")
    lines.extend(_format_explore_callers(detail.callers))
    if detail.callees:
        shown = ", ".join(_format_callee_ref(g) for g in group_neighbors(detail.callees)[:6])
        lines.append(f"callees: {shown}")
    return "\n".join(lines)
