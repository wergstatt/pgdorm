"""Stat-first incremental repository extraction seeded from prior graph symbols."""

from collections.abc import Mapping, Sequence
from pathlib import Path

from pgdorm.codegraph._extract._linker import (
    RepoState,
    build_pyi_map,
    discover_source_files,
    emit_ffi_edges,
    ingest_file_content,
    ingest_python_facade,
    link_edges,
    new_repo_state,
    promote_cross_file_tables,
    record_api_short_name,
)
from pgdorm.codegraph._extract._py_extract import detect_python_roots, extract_python_details
from pgdorm.codegraph._extract._rs_extract import extract_rust_details
from pgdorm.codegraph._extract._rs_scope import register_rust_reexports, seed_rust_symbol
from pgdorm.codegraph._extract._types import (
    ExistingFileMeta,
    IncrementalExtractionResult,
    LanguageKind,
    NodeKind,
    SeedSymbol,
    content_hash_sha256,
)

__all__ = ["extract_changed_files", "extract_incremental", "scan_changed_files"]


def _detect_changes(
    discovered: tuple[Path, ...],
    resolved_root: Path,
    existing_files: Mapping[str, ExistingFileMeta],
) -> tuple[frozenset[str], list[tuple[str, bytes, int]], int]:
    present: set[str] = set()
    changed: list[tuple[str, bytes, int]] = []
    unchanged = 0
    for fpath in discovered:
        rel = fpath.relative_to(resolved_root).as_posix()
        present.add(rel)
        stat = fpath.stat()
        prev = existing_files.get(rel)
        if (
            prev is not None
            and stat.st_size == prev.size_bytes
            and stat.st_mtime_ns == prev.mtime_ns
        ):
            unchanged += 1
            continue
        raw = fpath.read_bytes()
        if prev is not None and content_hash_sha256(raw) == prev.content_hash:
            unchanged += 1
            continue
        changed.append((rel, raw, stat.st_mtime_ns))
    return frozenset(present), changed, unchanged


def _seed_python_symbol(
    sym: SeedSymbol, st: RepoState, primary_pyi: dict[str, str], extra_pyi: dict[str, str]
) -> None:
    if sym.kind_id == NodeKind.FILE:
        st.py_file_keys[sym.file_path] = sym.symbol_key
        st.py_file_key_set.add(sym.symbol_key)
        if sym.qualified_name and sym.qualified_name != sym.file_path:
            st.py_symbols[sym.qualified_name] = sym.symbol_key
            st.py_sym_keys.add(sym.symbol_key)
        return
    st.py_symbols[sym.qualified_name] = sym.symbol_key
    st.py_sym_keys.add(sym.symbol_key)
    if sym.kind_id == NodeKind.PG_TABLE or sym.is_abstract_table:
        st.py_pg_bases[sym.symbol_key] = sym.schema_name
    is_exported = not sym.name.startswith("_")
    record_api_short_name(
        st.api_short_names, sym.qualified_name, sym.name, sym.symbol_key, is_exported
    )
    if is_exported and "." in sym.qualified_name:
        mod, leaf = sym.qualified_name.rsplit(".", maxsplit=1)
        st.py_seed_exports.setdefault(mod, set()).add(leaf)
    if sym.file_path.endswith(".pyi"):
        target = primary_pyi if sym.file_path.endswith("_pgdorm.pyi") else extra_pyi
        rel_qname = sym.symbol_key.removeprefix("py:")
        parts = rel_qname.split(".")
        short_q = (
            ".".join(parts[-2:]) if sym.kind_id == NodeKind.METHOD and len(parts) >= 2 else sym.name
        )
        target.setdefault(short_q, sym.symbol_key)
        target.setdefault(short_q.replace(".", "::"), sym.symbol_key)


def _seed_state(
    st: RepoState,
    seed_symbols: Sequence[SeedSymbol],
    present_paths: frozenset[str],
    changed_rels: set[str],
) -> dict[str, str]:
    primary_pyi: dict[str, str] = {}
    extra_pyi: dict[str, str] = {}
    for sym in seed_symbols:
        if sym.file_path not in present_paths or sym.file_path in changed_rels:
            continue
        if sym.language_id == LanguageKind.PYTHON:
            _seed_python_symbol(sym, st, primary_pyi, extra_pyi)
        elif sym.language_id == LanguageKind.RUST:
            seed_rust_symbol(sym, st.rs_scope)
    merged = dict(primary_pyi)
    for key, val in extra_pyi.items():
        merged.setdefault(key, val)
    return merged


def _load_facades(
    resolved_root: Path,
    py_roots: tuple[str, ...],
    changed_rels: set[str],
    st: RepoState,
) -> None:
    for root_name in py_roots:
        base = resolved_root / root_name
        if not base.is_dir():
            continue
        for init_path in sorted(base.rglob("__init__.py")):
            rel = init_path.relative_to(resolved_root).as_posix()
            if rel in changed_rels:
                continue
            text = init_path.read_bytes().decode("utf-8", errors="replace")
            det = extract_python_details(rel, text, root_names=py_roots)
            ingest_python_facade(det, st)
    crates_dir = resolved_root / "crates"
    if crates_dir.is_dir():
        for lib_rs in sorted(crates_dir.glob("*/src/lib.rs")):
            rel = lib_rs.relative_to(resolved_root).as_posix()
            if rel in changed_rels:
                continue
            text = lib_rs.read_bytes().decode("utf-8", errors="replace")
            det_rs = extract_rust_details(rel, text)
            register_rust_reexports(rel, det_rs, st.rs_scope)


def scan_changed_files(
    root: Path,
    existing_files: Mapping[str, ExistingFileMeta],
    *,
    paths: Sequence[str] | None = None,
) -> tuple[frozenset[str], list[tuple[str, bytes, int]], int]:
    """Discover files and return `(present_paths, changed_blobs, unchanged_count)`."""
    resolved_root = root.resolve()
    discovered = discover_source_files(resolved_root, include_paths=paths)
    return _detect_changes(discovered, resolved_root, existing_files)


def extract_changed_files(
    root: Path,
    *,
    present_paths: frozenset[str],
    changed: Sequence[tuple[str, bytes, int]],
    unchanged_count: int,
    seed_symbols: Sequence[SeedSymbol] = (),
) -> IncrementalExtractionResult:
    """Run incremental extraction only on pre-detected `changed` file blobs."""
    if not changed:
        return IncrementalExtractionResult(
            present_paths=present_paths,
            changed_files=(),
            symbols=(),
            edges=(),
            unchanged_count=unchanged_count,
        )
    resolved_root = root.resolve()
    py_roots = detect_python_roots(resolved_root)
    changed_rels = {rel for rel, _, _ in changed}
    st = new_repo_state(resolved_root)
    seed_pyi = _seed_state(st, seed_symbols, present_paths, changed_rels)
    _load_facades(resolved_root, py_roots, changed_rels, st)
    for rel, raw, mtime_ns in changed:
        ingest_file_content(rel, raw.decode("utf-8", errors="replace"), mtime_ns, py_roots, st)
    promote_cross_file_tables(py_roots, st)
    linked = link_edges(st.raw_edges, st)
    if st.rs_details:
        pyi_map = build_pyi_map(st.py_details)
        for key, val in seed_pyi.items():
            pyi_map.setdefault(key, val)
        linked.extend(emit_ffi_edges(st.rs_details, pyi_map))
    return IncrementalExtractionResult(
        present_paths=present_paths,
        changed_files=tuple(st.all_files),
        symbols=tuple(st.all_symbols),
        edges=tuple(linked),
        unchanged_count=unchanged_count,
    )


def extract_incremental(
    root: Path,
    *,
    existing_files: Mapping[str, ExistingFileMeta],
    seed_symbols: Sequence[SeedSymbol] = (),
    paths: Sequence[str] | None = None,
) -> IncrementalExtractionResult:
    present_paths, changed, unchanged_count = scan_changed_files(root, existing_files, paths=paths)
    return extract_changed_files(
        root,
        present_paths=present_paths,
        changed=changed,
        unchanged_count=unchanged_count,
        seed_symbols=seed_symbols,
    )
