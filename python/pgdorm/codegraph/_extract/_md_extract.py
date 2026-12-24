"""Pure-stdlib Markdown documentation extractor for `docs/**/*.md` and READMEs."""

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    content_hash_sha256,
    file_symbol_key,
)

__all__ = ["extract_markdown_file", "scan_doc_anchors", "slugify_heading"]

_DOC_ANCHOR_RE = re.compile(r"#\s*---\s*doc:([A-Za-z0-9_.-]+)\s*---")

_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_DORM_MARKER_RE = re.compile(r"<!--\s*dorm:(code|test-code)\s+([^\s#]+)(?:#([^\s-]+))?")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_PG_REF_RE = re.compile(r"\b(?:pgd|pg|pgdorm)\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)")
_PASCAL_RE = re.compile(r"^([A-Z][A-Za-z0-9_]+)(?:\(\))?$")
_SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")
_NON_API_WORDS: frozenset[str] = frozenset(
    {"True", "False", "None", "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "README", "SQL"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _HeadingRec:
    level: int
    title: str
    slug: str
    symbol_key: str
    start_line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _MdAcc:
    file_path: str
    file_key: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    seen_slugs: dict[str, int] = field(default_factory=dict)
    headings: list[_HeadingRec] = field(default_factory=list)


def slugify_heading(title: str) -> str:
    cleaned = title.replace("`", "").strip().lower()
    slug = _SLUG_STRIP_RE.sub("-", cleaned).strip("-")
    return slug or "section"


def _doc_edge(file_path: str, source_key: str, target_key: str, line: int) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path,
        source_key=source_key,
        target_key=target_key,
        kind_id=EdgeKind.DOCUMENTS,
        provenance_id=ProvenanceKind.DOC_LINK,
        line=line,
        confidence=60,
    )


def _unique_slug(title: str, seen: dict[str, int]) -> str:
    base = slugify_heading(title)
    count = seen.get(base, 0) + 1
    seen[base] = count
    return base if count == 1 else f"{base}-{count}"


def _extract_code_block_refs(source: str) -> list[tuple[str, str]]:
    refs: dict[tuple[str, str], None] = {
        ("doc_ref", m.group(1)): None for m in _PG_REF_RE.finditer(source)
    }
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError:
        return sorted(refs)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in ("pgd", "pg", "pgdorm")
        ):
            refs[("doc_ref", node.attr)] = None
        elif (
            isinstance(node, ast.Name)
            and node.id not in _NON_API_WORDS
            and _PASCAL_RE.match(node.id)
        ):
            refs[("doc_bare", node.id)] = None
    return sorted(refs)


def _extract_inline_refs(line: str) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for span in _INLINE_CODE_RE.findall(line):
        stripped = span.strip()
        if m := _PG_REF_RE.match(stripped):
            refs.append(("doc_ref", m.group(1)))
        elif (m := _PASCAL_RE.match(stripped)) and m.group(1) not in _NON_API_WORDS:
            refs.append(("doc_bare", m.group(1)))
    return refs


def _emit_marker(acc: _MdAcc, line: str, line_no: int, scope_key: str) -> bool:
    matched = False
    for match in _DORM_MARKER_RE.finditer(line):
        matched = True
        kind, path_part, anchor = match.group(1), match.group(2), match.group(3)
        prefix = "doc_code" if kind == "code" else "doc_test"
        target = f"{prefix}:{path_part}#{anchor}" if anchor else f"{prefix}:{path_part}"
        acc.edges.append(_doc_edge(acc.file_path, scope_key, target, line_no))
    return matched


def _flush_headings(acc: _MdAcc, total_lines: int) -> None:
    for idx, heading in enumerate(acc.headings):
        end_line = total_lines
        for later in acc.headings[idx + 1 :]:
            if later.level <= heading.level:
                end_line = max(heading.start_line, later.start_line - 1)
                break
        acc.symbols.append(
            ExtractedSymbol(
                file_path=acc.file_path,
                symbol_key=heading.symbol_key,
                kind_id=NodeKind.DOC_SECTION,
                language_id=LanguageKind.MARKDOWN,
                name=heading.title,
                qualified_name=f"{acc.file_path}::#{heading.slug}",
                signature=f"{'#' * heading.level} {heading.title}",
                start_line=heading.start_line,
                end_line=end_line,
            )
        )
        acc.edges.append(
            ExtractedEdge(
                file_path=acc.file_path,
                source_key=acc.file_key,
                target_key=heading.symbol_key,
                kind_id=EdgeKind.CONTAINS,
                provenance_id=ProvenanceKind.STRUCTURAL,
                line=heading.start_line,
            )
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _FenceState:
    char: str = ""
    length: int = 0
    lang: str = ""
    start_line: int = 0
    lines: list[str] = field(default_factory=list)


def _step_fence(acc: _MdAcc, fence: _FenceState, line: str, scope_key: str) -> _FenceState:
    stripped = line.strip()
    if stripped.startswith(fence.char * fence.length) and not stripped.strip(fence.char):
        if fence.lang in ("python", "py"):
            for prefix, ref in _extract_code_block_refs("\n".join(fence.lines)):
                acc.edges.append(
                    _doc_edge(acc.file_path, scope_key, f"{prefix}:{ref}", fence.start_line)
                )
        return _FenceState()
    fence.lines.append(line)
    return fence


def _scan_lines(acc: _MdAcc, lines: list[str]) -> None:
    scope_key = acc.file_key
    fence = _FenceState()
    for idx, line in enumerate(lines, start=1):
        if fence.char:
            fence = _step_fence(acc, fence, line, scope_key)
            continue
        if fmatch := _FENCE_RE.match(line.lstrip()):
            marker = fmatch.group(1)
            fence = _FenceState(
                char=marker[0], length=len(marker), lang=fmatch.group(2).lower(), start_line=idx
            )
            continue
        if _emit_marker(acc, line, idx, scope_key):
            continue
        if hmatch := _HEADING_RE.match(line):
            level, title = len(hmatch.group(1)), hmatch.group(2).strip()
            slug = _unique_slug(title, acc.seen_slugs)
            scope_key = f"{acc.file_path}::#{slug}"
            acc.headings.append(
                _HeadingRec(
                    level=level, title=title, slug=slug, symbol_key=scope_key, start_line=idx
                )
            )
            continue
        for prefix, ref in _extract_inline_refs(line):
            acc.edges.append(_doc_edge(acc.file_path, scope_key, f"{prefix}:{ref}", idx))


def scan_doc_anchors(source_text: str, fkey: str, symbols: list[ExtractedSymbol]) -> dict[str, str]:
    anchors: dict[str, str] = {}
    for line_no, line in enumerate(source_text.splitlines(), start=1):
        if (match := _DOC_ANCHOR_RE.search(line)) is None:
            continue
        target = fkey
        for sym in symbols:
            if sym.kind_id != NodeKind.FILE and sym.start_line <= line_no <= sym.end_line:
                target = sym.symbol_key
        anchors[match.group(1)] = target
    return anchors


def extract_markdown_file(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
) -> ExtractionResult:
    raw = source_text.encode("utf-8")
    lines = source_text.splitlines()
    ext_file = ExtractedFile(
        file_path=file_path,
        language_id=LanguageKind.MARKDOWN,
        content_hash=content_hash_sha256(raw),
        size_bytes=len(raw),
        mtime_ns=mtime_ns,
        source_text=source_text,
    )
    fkey = file_symbol_key(file_path)
    file_node = ExtractedSymbol(
        file_path=file_path,
        symbol_key=fkey,
        kind_id=NodeKind.FILE,
        language_id=LanguageKind.MARKDOWN,
        name=Path(file_path).name,
        qualified_name=file_path,
        signature="",
        start_line=1,
        end_line=max(1, len(lines)),
    )
    acc = _MdAcc(file_path=file_path, file_key=fkey, symbols=[file_node])
    _scan_lines(acc, lines)
    _flush_headings(acc, max(1, len(lines)))
    return ExtractionResult(files=(ext_file,), symbols=tuple(acc.symbols), edges=tuple(acc.edges))
