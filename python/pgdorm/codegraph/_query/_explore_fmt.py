"""Explore block, health badge, and neighbor grouping formatters for `_query`."""

import re
from collections.abc import Sequence
from pathlib import Path

from pgdorm.codegraph._query._models import (
    EscapeHatchRef,
    GroupedNeighbor,
    NodeDetail,
    SymbolMatch,
    file_priority_rank,
    is_doc_path,
    is_test_path,
    partition_neighbors,
)

_MAX_INLINE_LINES = 5
_CAMEL_1_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def tokenize_search_query(query: str) -> tuple[str, ...]:
    s1 = _CAMEL_1_RE.sub(r"\1 \2", query)
    s2 = _CAMEL_2_RE.sub(r"\1 \2", s1)
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in _TOKEN_RE.findall(s2):
        low = tok.lower()
        if low and low not in seen:
            seen.add(low)
            tokens.append(low)
    return tuple(tokens)


def _count_matched_tokens(sym: SymbolMatch, tokens: Sequence[str]) -> int:
    if not tokens:
        return 0
    haystack = f"{sym.name} {sym.qualified_name} {sym.file_path}".lower()
    return sum(1 for tok in tokens if tok in haystack)


def _match_tier(sym: SymbolMatch, q: str) -> int:
    basename = Path(sym.file_path).name
    stem = Path(sym.file_path).stem
    if not q or sym.symbol_key == q:
        return 0
    if sym.qualified_name == q:
        return 1
    if sym.name == q:
        return 2
    if q in (basename, stem, sym.file_path):
        return 3
    ql = q.lower()
    if sym.name.lower() == ql or sym.qualified_name.lower() == ql:
        return 4
    return 5 if ql in sym.name.lower() else 6


def symbol_sort_key(
    sym: SymbolMatch,
    *,
    focal_query: str = "",
    query_tokens: Sequence[str] = (),
    fts_rank: float = 0.0,
) -> tuple[int, int, int, float, int, int, str, int, str]:
    q = focal_query.strip()
    basename = Path(sym.file_path).name
    tier = _match_tier(sym, q)
    matched = _count_matched_tokens(sym, query_tokens)
    file_first = 0 if (sym.kind == "FILE" and q in (basename, sym.file_path)) else 1
    exp_rank = 0 if sym.is_exported else 1
    return (
        tier,
        -matched,
        file_priority_rank(sym.file_path),
        -round(fts_rank, 4),
        file_first,
        exp_rank,
        sym.file_path,
        sym.start_line,
        sym.qualified_name,
    )


def select_explore_matches(
    matches: Sequence[SymbolMatch],
    limit: int,
    *,
    include_docs: bool = False,
    include_tests: bool = False,
) -> list[SymbolMatch]:
    filtered: list[SymbolMatch] = []
    for sym in matches:
        is_doc = is_doc_path(sym.file_path) or sym.kind == "DOC_SECTION"
        is_tst = is_test_path(sym.file_path)
        if (is_doc and not include_docs) or (is_tst and not include_tests):
            continue
        filtered.append(sym)
    chosen = filtered or list(matches)
    return chosen[: max(0, limit)]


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
    if not callers:
        return []
    lines: list[str] = []
    code_c, test_c, doc_c = partition_neighbors(callers)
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
    else:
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
