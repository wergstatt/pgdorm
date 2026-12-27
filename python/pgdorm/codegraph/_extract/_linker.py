"""Cross-file Python/Rust/FFI/Markdown linker and two-phase incremental extractor."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from pgdorm.codegraph._extract._discover import discover_source_files
from pgdorm.codegraph._extract._linker_helpers import (
    RepoState,
    emit_ffi_edges,
    ingest_py_details,
    ingest_python_facade,
    ingest_seed_symbols,
    is_star_exported,
    new_repo_state,
    promote_cross_file_tables,
    record_api_short_name,
    resolve_doc_target,
    resolve_py_facade,
    resolve_py_for_file,
    star_match,
)
from pgdorm.codegraph._extract._md_extract import extract_markdown_file
from pgdorm.codegraph._extract._py_extract import extract_python_details
from pgdorm.codegraph._extract._rs_extract import RustFileDetails, extract_rust_details
from pgdorm.codegraph._extract._rs_scope import ingest_rust_details, resolve_rust_edge
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExistingFileMeta,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    IncrementalExtractionResult,
    LanguageKind,
    SeedSymbol,
    detect_language,
)

_star_match = star_match
_is_star_exported = is_star_exported
_resolve_py_facade = resolve_py_facade
_resolve_py_for_file = resolve_py_for_file

_PY_LINKED_EDGES: frozenset[int] = frozenset(
    {
        int(EdgeKind.IMPORTS),
        int(EdgeKind.TYPE_ONLY_IMPORT),
        int(EdgeKind.CALLS),
        int(EdgeKind.EXTENDS),
        int(EdgeKind.INSTANTIATES),
        int(EdgeKind.REFERENCES),
        int(EdgeKind.READS_TABLE),
        int(EdgeKind.WRITES_TABLE),
        int(EdgeKind.READS_COLUMN),
        int(EdgeKind.WRITES_COLUMN),
        int(EdgeKind.FK_REFERENCES),
        int(EdgeKind.REGISTERS_IN),
    }
)


def _link_py_edge(edge: ExtractedEdge, st: RepoState) -> ExtractedEdge | None:
    new_src = edge.source_key
    new_tgt = edge.target_key
    if new_src.startswith("py:") and edge.kind_id == int(EdgeKind.REGISTERS_IN):
        new_src = resolve_py_for_file(new_src[3:], edge.file_path, st)
    if new_tgt.startswith("py:"):
        new_tgt = resolve_py_for_file(new_tgt[3:], edge.file_path, st)
        if edge.kind_id == int(EdgeKind.REFERENCES):
            resolved_q = new_tgt.removeprefix("py:")
            if resolved_q in st.py_modules or new_tgt.startswith("file:"):
                return None
    if new_src == edge.source_key and new_tgt == edge.target_key:
        return edge
    return replace(edge, source_key=new_src, target_key=new_tgt)


def _link_single_edge(edge: ExtractedEdge, st: RepoState) -> ExtractedEdge | None:
    if edge.kind_id == int(EdgeKind.DOCUMENTS):
        resolved = resolve_doc_target(edge.target_key, st)
        return replace(edge, target_key=resolved) if resolved is not None else None
    if edge.file_path.endswith(".rs"):
        return resolve_rust_edge(edge, st.rs_scope)
    if edge.kind_id in _PY_LINKED_EDGES:
        return _link_py_edge(edge, st)
    return edge


def _link_all_edges(
    edges: Sequence[ExtractedEdge],
    rs_details_list: Sequence[RustFileDetails],
    st: RepoState,
) -> tuple[ExtractedEdge, ...]:
    linked = [out for edge in edges if (out := _link_single_edge(edge, st)) is not None]
    emit_ffi_edges(rs_details_list, st, linked)
    return tuple(linked)


def _load_unchanged_facades(root: Path, changed_paths: set[str], st: RepoState) -> None:
    for init_path in sorted(root.rglob("__init__.py")):
        try:
            rel = init_path.relative_to(root).as_posix()
        except ValueError:
            continue
        if rel in changed_paths or any(part.startswith(".") for part in Path(rel).parts):
            continue
        try:
            src = init_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        ingest_python_facade(extract_python_details(rel, src, root_names=st.py_roots), st)


def _extract_one_source(
    rel: str,
    text: str,
    mtime_ns: int,
    st: RepoState,
    *,
    files: list[ExtractedFile],
    symbols: list[ExtractedSymbol],
    raw_edges: list[ExtractedEdge],
    rs_details: list[RustFileDetails],
) -> None:
    lang = detect_language(rel)
    if lang == LanguageKind.PYTHON:
        det = extract_python_details(rel, text, root_names=st.py_roots, mtime_ns=mtime_ns)
        ingest_py_details(det, st)
        res = det.result
    elif lang == LanguageKind.RUST:
        rdet = extract_rust_details(rel, text, mtime_ns=mtime_ns)
        ingest_rust_details(rdet, st.rs_scope)
        rs_details.append(rdet)
        res = rdet.result
    elif lang == LanguageKind.MARKDOWN:
        res = extract_markdown_file(rel, text, mtime_ns=mtime_ns)
    else:
        return
    files.extend(res.files)
    symbols.extend(res.symbols)
    raw_edges.extend(res.edges)


def scan_changed_files(
    root: Path,
    existing_files: Mapping[str, ExistingFileMeta],
    *,
    paths: Sequence[str] | None = None,
) -> tuple[frozenset[str], tuple[tuple[str, Path, int, int, str], ...], int]:
    resolved_root = Path(root).resolve()
    present: set[str] = set()
    changed: list[tuple[str, Path, int, int, str]] = []
    unchanged = 0
    for fpath in discover_source_files(resolved_root, include_paths=paths):
        try:
            st = fpath.stat()
        except OSError:
            continue
        rel = fpath.relative_to(resolved_root).as_posix()
        present.add(rel)
        prev = existing_files.get(rel)
        if prev is not None and prev.size_bytes == st.st_size and prev.mtime_ns == st.st_mtime_ns:
            unchanged += 1
            continue
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        if prev is not None and prev.content_hash == digest:
            unchanged += 1
            continue
        changed.append((rel, fpath, st.st_size, st.st_mtime_ns, text))
    return frozenset(present), tuple(changed), unchanged


def extract_changed_files(
    root: Path,
    *,
    present_paths: frozenset[str],
    changed: Sequence[tuple[str, Path, int, int, str]],
    unchanged_count: int,
    seed_symbols: Sequence[SeedSymbol] = (),
) -> IncrementalExtractionResult:
    if not changed:
        return IncrementalExtractionResult(
            present_paths=present_paths,
            changed_files=(),
            symbols=(),
            edges=(),
            unchanged_count=unchanged_count,
        )
    st = new_repo_state(root)
    ingest_seed_symbols(seed_symbols, st)
    _load_unchanged_facades(st.root, {rel for rel, _, _, _, _ in changed}, st)

    files: list[ExtractedFile] = []
    symbols: list[ExtractedSymbol] = []
    raw_edges: list[ExtractedEdge] = []
    rs_details: list[RustFileDetails] = []
    for rel, _, _, mtime_ns, text in changed:
        _extract_one_source(
            rel,
            text,
            mtime_ns,
            st,
            files=files,
            symbols=symbols,
            raw_edges=raw_edges,
            rs_details=rs_details,
        )
    promoted = promote_cross_file_tables(symbols, st)
    linked_edges = _link_all_edges(raw_edges, rs_details, st)
    return IncrementalExtractionResult(
        present_paths=present_paths,
        changed_files=tuple(files),
        symbols=tuple(promoted),
        edges=linked_edges,
        unchanged_count=unchanged_count,
    )


def extract_incremental(
    root: Path,
    *,
    existing_files: Mapping[str, ExistingFileMeta],
    seed_symbols: Sequence[SeedSymbol] = (),
    paths: Sequence[str] | None = None,
) -> IncrementalExtractionResult:
    present, changed, unchanged = scan_changed_files(root, existing_files, paths=paths)
    return extract_changed_files(
        root,
        present_paths=present,
        changed=changed,
        unchanged_count=unchanged,
        seed_symbols=seed_symbols,
    )


def extract_repository(
    root: Path,
    *,
    paths: Sequence[str] | None = None,
) -> ExtractionResult:
    st = new_repo_state(root)
    files: list[ExtractedFile] = []
    symbols: list[ExtractedSymbol] = []
    raw_edges: list[ExtractedEdge] = []
    rs_details: list[RustFileDetails] = []
    for fpath in discover_source_files(st.root, include_paths=paths):
        try:
            mtime_ns = fpath.stat().st_mtime_ns
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = fpath.relative_to(st.root).as_posix()
        _extract_one_source(
            rel,
            text,
            mtime_ns,
            st,
            files=files,
            symbols=symbols,
            raw_edges=raw_edges,
            rs_details=rs_details,
        )
    promoted = promote_cross_file_tables(symbols, st)
    linked_edges = _link_all_edges(raw_edges, rs_details, st)
    return ExtractionResult(files=tuple(files), symbols=tuple(promoted), edges=linked_edges)


__all__ = [
    "RepoState",
    "extract_changed_files",
    "extract_incremental",
    "extract_repository",
    "ingest_python_facade",
    "new_repo_state",
    "record_api_short_name",
    "scan_changed_files",
]
