"""Markdown documentation section, `dorm:*` anchor, and symbol reference extractor."""

import ast
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    make_file_record,
    make_file_symbol,
)

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_DORM_CODE_RE = re.compile(r"<!--\s*dorm:code\s+([^\s>]+)")
_DORM_TEST_RE = re.compile(r"<!--\s*dorm:test-code\s+([^\s>]+)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")
_PGD_REF_RE = re.compile(r"^(?:pgd|pgdorm)\.(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)(?:\(\))?$")
_BARE_PASCAL_RE = re.compile(r"^([A-Z][A-Za-z0-9_]*)(?:\(\))?$")
_IGNORED_BARE: frozenset[str] = frozenset(
    {"None", "True", "False", "Any", "Self", "NotImplemented", "Ellipsis"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _MdState:
    file_path: str
    total_lines: int
    sections: list[tuple[str, str, str, int, int]] = field(default_factory=list)
    heading_stack: list[tuple[int, int]] = field(default_factory=list)
    slug_counts: dict[str, int] = field(default_factory=dict)
    edges: list[ExtractedEdge] = field(default_factory=list)
    seen_edges: set[tuple[str, str, int]] = field(default_factory=set)


def slugify_heading(text: str) -> str:
    cleaned = text.replace("`", "").strip().lower()
    slug = _SLUG_STRIP_RE.sub("-", cleaned).strip("-")
    return slug or "section"


def _emit_doc_edge(st: _MdState, source_key: str, target_key: str, line: int) -> None:
    key = (source_key, target_key, line)
    if key in st.seen_edges:
        return
    st.seen_edges.add(key)
    st.edges.append(
        ExtractedEdge(
            file_path=st.file_path,
            source_key=source_key,
            target_key=target_key,
            kind_id=int(EdgeKind.DOCUMENTS),
            provenance_id=int(ProvenanceKind.DOC_LINK),
            line=line,
        )
    )


def _extract_inline_refs(st: _MdState, line: str, source_key: str, line_no: int) -> None:
    for match in _INLINE_CODE_RE.finditer(line):
        token = match.group(1).strip()
        if not token or " " in token:
            continue
        if (m_pgd := _PGD_REF_RE.match(token)) is not None:
            sym_name = m_pgd.group(1)
            if sym_name not in _IGNORED_BARE:
                _emit_doc_edge(st, source_key, f"doc_ref:{sym_name}", line_no)
        elif (m_bare := _BARE_PASCAL_RE.match(token)) is not None:
            sym_name = m_bare.group(1)
            if sym_name not in _IGNORED_BARE:
                _emit_doc_edge(st, source_key, f"doc_bare:{sym_name}", line_no)


def _collect_pgd_aliases(tree: ast.Module) -> set[str]:
    pgd_aliases: set[str] = {"pgd", "pgdorm"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import):
            continue
        for alias in node.names:
            if alias.name == "pgdorm" or alias.name.startswith("pgdorm."):
                pgd_aliases.add(alias.asname or alias.name.split(".", maxsplit=1)[0])
    return pgd_aliases


def _extract_fenced_python_refs(
    st: _MdState,
    code_lines: list[str],
    start_line: int,
    source_key: str,
) -> None:
    try:
        tree = ast.parse("\n".join(code_lines))
    except SyntaxError, ValueError:
        return
    pgd_aliases = _collect_pgd_aliases(tree)
    for node in ast.walk(tree):
        line_no = start_line + getattr(node, "lineno", 1) - 1
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in pgd_aliases
            and not node.attr.startswith("_")
        ):
            _emit_doc_edge(st, source_key, f"doc_ref:{node.attr}", line_no)
        elif (
            isinstance(node, ast.Name)
            and _BARE_PASCAL_RE.match(node.id)
            and node.id not in _IGNORED_BARE
        ):
            _emit_doc_edge(st, source_key, f"doc_bare:{node.id}", line_no)


def _close_open_headings(st: _MdState, level: int, end_line: int) -> None:
    while st.heading_stack and st.heading_stack[-1][0] >= level:
        _, sec_idx = st.heading_stack.pop()
        title, qname, sig, s_line, _ = st.sections[sec_idx]
        st.sections[sec_idx] = (title, qname, sig, s_line, max(s_line, end_line))


def _record_heading(st: _MdState, stripped: str, match: re.Match[str], line_no: int) -> str:
    level = len(match.group(1))
    title = match.group(2).strip()
    _close_open_headings(st, level, line_no - 1)
    base_slug = slugify_heading(title)
    count = st.slug_counts.get(base_slug, 0) + 1
    st.slug_counts[base_slug] = count
    slug = base_slug if count == 1 else f"{base_slug}-{count}"
    qname = f"{st.file_path}::#{slug}"
    sec_idx = len(st.sections)
    st.sections.append((title, qname, stripped, line_no, st.total_lines))
    st.heading_stack.append((level, sec_idx))
    return f"doc:{qname}"


def _scan_body_line(st: _MdState, line: str, source_key: str, line_no: int) -> None:
    for m_code in _DORM_CODE_RE.finditer(line):
        _emit_doc_edge(st, source_key, f"doc_code:{m_code.group(1)}", line_no)
    for m_test in _DORM_TEST_RE.finditer(line):
        _emit_doc_edge(st, source_key, f"doc_test:{m_test.group(1)}", line_no)
    _extract_inline_refs(st, line, source_key, line_no)


def _build_md_symbols(
    file_path: str, file_sym: ExtractedSymbol, st: _MdState
) -> tuple[ExtractedSymbol, ...]:
    symbols: list[ExtractedSymbol] = [file_sym]
    for title, qname, sig, s_line, e_line in st.sections:
        sec_key = f"doc:{qname}"
        symbols.append(
            ExtractedSymbol(
                file_path=file_path,
                symbol_key=sec_key,
                kind_id=int(NodeKind.DOC_SECTION),
                language_id=int(LanguageKind.MARKDOWN),
                name=title,
                qualified_name=qname,
                signature=sig,
                start_line=s_line,
                end_line=e_line,
                is_exported=True,
            )
        )
        st.edges.append(
            ExtractedEdge(
                file_path=file_path,
                source_key=file_sym.symbol_key,
                target_key=sec_key,
                kind_id=int(EdgeKind.CONTAINS),
                provenance_id=int(ProvenanceKind.AST),
                line=s_line,
            )
        )
    return tuple(symbols)


def extract_markdown_file(file_path: str, source: str, *, mtime_ns: int = 0) -> ExtractionResult:
    file_rec = make_file_record(file_path, int(LanguageKind.MARKDOWN), source, mtime_ns=mtime_ns)
    file_sym = make_file_symbol(file_path, int(LanguageKind.MARKDOWN), source)
    lines = source.splitlines()
    st = _MdState(file_path=file_path, total_lines=max(1, len(lines)))

    fence_marker, fence_lang, fence_start = "", "", 1
    fence_lines: list[str] = []
    current_source = file_sym.symbol_key

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if fence_marker:
            if stripped.startswith(fence_marker) and stripped.strip(fence_marker[0]) == "":
                if fence_lang in ("py", "python", "py3"):
                    _extract_fenced_python_refs(st, fence_lines, fence_start, current_source)
                fence_marker, fence_lang, fence_lines = "", "", []
            else:
                fence_lines.append(line)
        elif (m_fence := _FENCE_RE.match(stripped)) is not None:
            fence_marker, fence_lang, fence_lines, fence_start = (
                m_fence.group(1),
                m_fence.group(2).lower(),
                [],
                idx + 1,
            )
        elif (m_head := _HEADING_RE.match(stripped)) is not None:
            current_source = _record_heading(st, stripped, m_head, idx)
        else:
            _scan_body_line(st, line, current_source, idx)

    _close_open_headings(st, 0, st.total_lines)
    return ExtractionResult(
        files=(file_rec,),
        symbols=_build_md_symbols(file_path, file_sym, st),
        edges=tuple(st.edges),
    )


def record_api_short_name(
    shorts: dict[str, str | None],
    qualified_name: str,
    name: str,
    symbol_key: str,
    is_exported: bool,
) -> None:
    if not is_exported or name.startswith("_") or not qualified_name.startswith("pgdorm."):
        return
    if any(seg.startswith("_") for seg in qualified_name.split(".")[1:-1]):
        return
    if name not in shorts:
        shorts[name] = symbol_key
    elif shorts[name] != symbol_key:
        shorts[name] = None


def _resolve_anchor_in_file(
    fp: str,
    anchor: str,
    *,
    doc_anchors: Mapping[tuple[str, str], str],
    file_symbol_names: Mapping[tuple[str, str], str],
    file_symbols: Mapping[str, str],
) -> str:
    if anchor:
        if (fp, anchor) in doc_anchors:
            return doc_anchors[(fp, anchor)]
        if (fp, anchor) in file_symbol_names:
            return file_symbol_names[(fp, anchor)]
    return file_symbols[fp]


def resolve_doc_ref_target(
    raw_target: str,
    *,
    file_symbols: Mapping[str, str],
    doc_anchors: Mapping[tuple[str, str], str],
    file_symbol_names: Mapping[tuple[str, str], str],
    api_short_names: Mapping[str, str | None],
    py_sym_keys: set[str],
    resolve_facade: Callable[[str], str],
) -> str | None:
    result: str | None = raw_target
    if raw_target.startswith("doc_code:"):
        mod_part, _, anchor = raw_target[len("doc_code:") :].partition("#")
        result = None
        for fp in (f"examples/{mod_part}.py", f"{mod_part}.py"):
            if fp in file_symbols:
                result = _resolve_anchor_in_file(
                    fp,
                    anchor,
                    doc_anchors=doc_anchors,
                    file_symbol_names=file_symbol_names,
                    file_symbols=file_symbols,
                )
                break
    elif raw_target.startswith("doc_test:"):
        fp, _, anchor = raw_target[len("doc_test:") :].partition("#")
        result = (
            _resolve_anchor_in_file(
                fp,
                anchor,
                doc_anchors=doc_anchors,
                file_symbol_names=file_symbol_names,
                file_symbols=file_symbols,
            )
            if fp in file_symbols
            else None
        )
    elif raw_target.startswith("doc_ref:"):
        name = raw_target[len("doc_ref:") :]
        resolved = resolve_facade(f"pgdorm.{name}")
        result = resolved if resolved in py_sym_keys else api_short_names.get(name)
    elif raw_target.startswith("doc_bare:"):
        result = api_short_names.get(raw_target[len("doc_bare:") :])
    return result
