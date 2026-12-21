"""Repository discovery, cross-file Python/Rust/Doc linking, and PyO3 FFI edges."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._discover import (
    DEFAULT_SKIP_DIRS,
    SOURCE_EXTENSIONS,
    detect_python_roots,
    discover_source_files,
)
from pgdorm.codegraph._extract._md_extract import extract_markdown_file
from pgdorm.codegraph._extract._py_extract import PythonFileDetails, extract_python_details
from pgdorm.codegraph._extract._rs_extract import (
    PyO3Export,
    RustFileDetails,
    extract_rust_details,
)
from pgdorm.codegraph._extract._rs_scope import (
    RustScopeIndex,
    ingest_rust_details,
    load_crate_deps,
    resolve_rust_owner,
    resolve_rust_target,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    detect_language,
    file_symbol_key,
)

__all__ = [
    "DEFAULT_SKIP_DIRS",
    "SOURCE_EXTENSIONS",
    "RepoState",
    "build_pyi_map",
    "discover_source_files",
    "emit_ffi_edges",
    "extract_repository",
    "ingest_file_content",
    "ingest_python_facade",
    "link_edges",
    "new_repo_state",
    "promote_cross_file_tables",
    "record_api_short_name",
]

_MAX_FACADE_DEPTH = 8


@dataclass(frozen=True, kw_only=True, slots=True)
class RepoState:
    py_details: list[PythonFileDetails]
    rs_details: list[RustFileDetails]
    all_files: list[ExtractedFile]
    all_symbols: list[ExtractedSymbol]
    raw_edges: list[ExtractedEdge]
    py_symbols: dict[str, str]
    py_sym_keys: set[str]
    py_file_key_set: set[str]
    py_reexports: dict[str, dict[str, str]]
    py_star_reexports: dict[str, tuple[str, ...]]
    py_exports: dict[str, frozenset[str]]
    py_seed_exports: dict[str, set[str]]
    py_file_stars: dict[str, tuple[str, ...]]
    py_file_keys: dict[str, str]
    py_anchors: dict[str, str]
    py_pg_bases: dict[str, str]
    rs_scope: RustScopeIndex
    api_short_names: dict[str, str | None]


def new_repo_state(resolved_root: Path) -> RepoState:
    return RepoState(
        py_details=[], rs_details=[], all_files=[], all_symbols=[], raw_edges=[],
        py_symbols={}, py_sym_keys=set(), py_file_key_set=set(),
        py_reexports={}, py_star_reexports={}, py_exports={}, py_seed_exports={},
        py_file_stars={}, py_file_keys={}, py_anchors={}, py_pg_bases={},
        rs_scope=RustScopeIndex(crate_deps=load_crate_deps(resolved_root)),
        api_short_names={},
    )  # fmt: skip


def record_api_short_name(
    short_names: dict[str, str | None], qname: str, name: str, sym_key: str, is_exported: bool
) -> None:
    if not is_exported or not qname.startswith("pgdorm."):
        return
    if any(part.startswith("_") and part != "_pgdorm" for part in qname.split(".")[1:]):
        return
    if name not in short_names:
        short_names[name] = sym_key
    elif short_names[name] != sym_key:
        short_names[name] = None


def _star_match(pkg: str, leaf: str, st: RepoState, seen: set[str]) -> str | None:
    for star_mod in st.py_star_reexports.get(pkg, ()):
        if star_mod in seen:
            continue
        seen.add(star_mod)
        exports = st.py_exports.get(star_mod)
        if exports is not None and leaf in exports:
            return f"{star_mod}.{leaf}"
        if exports is None and leaf in st.py_seed_exports.get(star_mod, ()):
            return f"{star_mod}.{leaf}"
        if (nested := _star_match(star_mod, leaf, st, seen)) is not None:
            return nested
    return None


def _resolve_member_facade(pkg: str, leaf: str, st: RepoState) -> str | None:
    if "." not in pkg:
        return None
    parent_sym = _resolve_py_facade(pkg, st)
    return st.py_symbols.get(f"{parent_sym[3:]}.{leaf}") if parent_sym.startswith("py:") else None


def _resolve_py_facade(target: str, st: RepoState) -> str:
    cur, seen = target, set[str]()
    for _ in range(_MAX_FACADE_DEPTH):
        if cur in st.py_symbols:
            return st.py_symbols[cur]
        if "." not in cur or cur in seen:
            break
        seen.add(cur)
        pkg, leaf = cur.rsplit(".", maxsplit=1)
        mapped = st.py_reexports.get(pkg, {}).get(leaf) or _star_match(pkg, leaf, st, {pkg})
        if mapped is None:
            member = _resolve_member_facade(pkg, leaf, st)
            return member if member is not None else f"py:{cur}"
        cur = mapped
    return st.py_symbols.get(cur, f"py:{cur}")


def _is_star_exported(star_mod: str, name: str, st: RepoState) -> bool:
    exports = st.py_exports.get(star_mod)
    if exports is not None and name in exports:
        return True
    if exports is None and name in st.py_seed_exports.get(star_mod, ()):
        return True
    return _star_match(star_mod, name, st, set()) is not None


def _resolve_py_for_file(raw: str, file_path: str, st: RepoState) -> str:
    if "." not in raw and (stars := st.py_file_stars.get(file_path)):
        for star_mod in stars:
            if _is_star_exported(star_mod, raw, st):
                resolved = _resolve_py_facade(f"{star_mod}.{raw}", st)
                if resolved in st.py_sym_keys:
                    return resolved
    return _resolve_py_facade(raw, st)


def _resolve_doc_code(spec: str, st: RepoState) -> str | None:
    slug, _, sym = spec.partition("#")
    rel_path = f"examples/{slug}.py"
    if sym:
        key = (
            st.py_anchors.get(f"{rel_path}::{sym}")
            or st.py_symbols.get(f"{slug}.{sym}")
            or st.py_symbols.get(f"examples.{slug}.{sym}")
        )
        if key is not None:
            return key
    return st.py_file_keys.get(rel_path)


def _resolve_doc_target(tgt: str, st: RepoState) -> str | None:
    if tgt.startswith("doc_code:"):
        return _resolve_doc_code(tgt.removeprefix("doc_code:"), st)
    if tgt.startswith("doc_test:"):
        tpath, _, anchor = tgt.removeprefix("doc_test:").partition("#")
        key = f"{tpath}::{anchor}"
        return (
            st.py_anchors.get(key)
            if anchor and key in st.py_anchors
            else st.py_file_keys.get(tpath)
        )
    ref = (
        tgt.removeprefix("doc_bare:")
        if tgt.startswith("doc_bare:")
        else tgt.removeprefix("doc_ref:")
    )
    if f"pgdorm.{ref}" in st.py_symbols:
        return st.py_symbols[f"pgdorm.{ref}"]
    resolved = _resolve_py_facade(f"pgdorm.{ref}", st)
    if resolved in st.py_sym_keys:
        return resolved
    return st.api_short_names.get(ref.rsplit(".", maxsplit=1)[-1])


def build_pyi_map(py_details: list[PythonFileDetails]) -> dict[str, str]:
    stub_map: dict[str, str] = {}
    ordered = sorted(
        py_details,
        key=lambda d: 0 if d.result.files[0].file_path.endswith("_pgdorm.pyi") else 1,
    )
    for det in ordered:
        if not det.result.files[0].file_path.endswith(".pyi"):
            continue
        prefix = f"{det.module_name}." if det.module_name else ""
        for sym in det.result.symbols:
            if sym.kind_id == NodeKind.FILE:
                continue
            rel_qname = sym.qualified_name.removeprefix(prefix)
            stub_map.setdefault(rel_qname, sym.symbol_key)
            stub_map.setdefault(rel_qname.replace(".", "::"), sym.symbol_key)
    return stub_map


def _lookup_ffi_target(
    exp: PyO3Export, class_renames: dict[str, str], pyi_map: dict[str, str]
) -> str | None:
    if exp.kind == "pymethod":
        py_owner = class_renames.get(exp.owner, exp.owner)
        return pyi_map.get(f"{py_owner}.{exp.python_name}") or pyi_map.get(
            f"{py_owner}::{exp.python_name}"
        )
    return pyi_map.get(exp.python_name)


def emit_ffi_edges(
    rs_details: list[RustFileDetails], pyi_map: dict[str, str]
) -> list[ExtractedEdge]:
    class_renames = {
        exp.rust_name: exp.python_name
        for det in rs_details
        for exp in det.pyo3_exports
        if exp.kind == "pyclass"
    }
    edges: list[ExtractedEdge] = []
    for det in rs_details:
        rel = det.result.files[0].file_path
        for exp in det.pyo3_exports:
            if (py_target := _lookup_ffi_target(exp, class_renames, pyi_map)) is not None:
                edges.append(
                    ExtractedEdge(
                        file_path=rel,
                        source_key=exp.symbol_key,
                        target_key=py_target,
                        kind_id=EdgeKind.FFI_BINDS,
                        provenance_id=ProvenanceKind.FFI_BRIDGE,
                        line=exp.line,
                    )
                )  # fmt: skip
    return edges


def _rewrite_edge(edge: ExtractedEdge, src: str, tgt: str) -> ExtractedEdge:
    if src == edge.source_key and tgt == edge.target_key:
        return edge
    return ExtractedEdge(
        file_path=edge.file_path, source_key=src, target_key=tgt,
        kind_id=edge.kind_id, provenance_id=edge.provenance_id, line=edge.line,
        confidence=edge.confidence, detail=edge.detail,
    )  # fmt: skip


def _link_rust_edge(edge: ExtractedEdge, src: str, tgt: str, st: RepoState) -> ExtractedEdge | None:
    if edge.kind_id == EdgeKind.IMPLEMENTS:
        src = resolve_rust_owner(src, edge.file_path, st.rs_scope)
    resolved = resolve_rust_target(tgt.removeprefix("rs:"), edge.file_path, st.rs_scope)
    if edge.kind_id == EdgeKind.CALLS and resolved in st.rs_scope.module_sym_keys:
        return None
    return _rewrite_edge(edge, src, resolved)


def _link_single_edge(edge: ExtractedEdge, st: RepoState) -> ExtractedEdge | None:
    src, tgt = edge.source_key, edge.target_key
    if edge.kind_id == EdgeKind.CONTAINS:
        return _rewrite_edge(edge, resolve_rust_owner(src, edge.file_path, st.rs_scope), tgt)
    if tgt.startswith(("ctx:", "hatch:")):
        return edge
    if edge.kind_id == EdgeKind.REGISTERS_IN and src.startswith("py:"):
        src = _resolve_py_for_file(src[3:], edge.file_path, st)
    if tgt.startswith(("doc_code:", "doc_test:", "doc_ref:", "doc_bare:")):
        resolved = _resolve_doc_target(tgt, st)
        return _rewrite_edge(edge, src, resolved) if resolved is not None else None
    if not tgt.startswith("py:"):
        return _link_rust_edge(edge, src, tgt, st)
    tgt = _resolve_py_for_file(tgt[3:], edge.file_path, st)
    if edge.kind_id == EdgeKind.REFERENCES and tgt in st.py_file_key_set:
        return None
    return _rewrite_edge(edge, src, tgt)


def link_edges(raw_edges: list[ExtractedEdge], st: RepoState) -> list[ExtractedEdge]:
    return [out for edge in raw_edges if (out := _link_single_edge(edge, st)) is not None]


def ingest_python_facade(det: PythonFileDetails, st: RepoState) -> None:
    if det.module_name:
        if det.reexports:
            st.py_reexports[det.module_name] = det.reexports
        if det.star_imports:
            st.py_star_reexports[det.module_name] = det.star_imports
        st.py_exports[det.module_name] = det.exported_names


def _symbol_pg_base_schema(sym: ExtractedSymbol) -> str | None:
    meta = dict(sym.metadata)
    if sym.kind_id == NodeKind.PG_TABLE or meta.get("is_abstract_table") is True:
        val = meta.get("schema_name")
        return val if isinstance(val, str) else ""
    return None


def _register_python_symbols(det: PythonFileDetails, st: RepoState) -> None:
    top_prefix = f"{det.module_name}." if det.module_name else ""
    for sym in det.result.symbols:
        if sym.kind_id == NodeKind.FILE:
            continue
        st.py_symbols[sym.qualified_name] = sym.symbol_key
        st.py_sym_keys.add(sym.symbol_key)
        if (schema := _symbol_pg_base_schema(sym)) is not None:
            st.py_pg_bases[sym.symbol_key] = schema
        is_top = sym.qualified_name == f"{top_prefix}{sym.name}"
        exported = (sym.name in det.exported_names) if is_top else sym.is_exported
        record_api_short_name(
            st.api_short_names, sym.qualified_name, sym.name, sym.symbol_key, exported
        )


def _collect_promoted_bases(
    st: RepoState, seen_bases: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    to_promote: dict[str, dict[str, str]] = {}
    for det in st.py_details:
        rel = det.result.files[0].file_path
        known = seen_bases.get(rel, {})
        local_keys = {s.symbol_key for s in det.result.symbols}
        for edge in det.result.edges:
            if edge.kind_id != EdgeKind.EXTENDS:
                continue
            raw_target = edge.target_key.removeprefix("py:")
            resolved = _resolve_py_for_file(raw_target, rel, st)
            if resolved in local_keys or resolved not in st.py_pg_bases:
                continue
            schema = st.py_pg_bases[resolved]
            if known.get(raw_target) != schema:
                to_promote.setdefault(rel, {})[raw_target] = schema
    return to_promote


def promote_cross_file_tables(py_roots: tuple[str, ...], st: RepoState) -> None:
    """Re-extract Python modules whose classes inherit from cross-file `pg.Table` bases."""
    if not st.py_pg_bases:
        return
    cumulative: dict[str, dict[str, str]] = {}
    while pending := _collect_promoted_bases(st, cumulative):
        for idx, det in enumerate(st.py_details):
            rel = det.result.files[0].file_path
            new_bases = pending.get(rel)
            if new_bases is None:
                continue
            merged = cumulative.setdefault(rel, {})
            merged.update(new_bases)
            frec = det.result.files[0]
            updated = extract_python_details(
                rel,
                frec.source_text,
                mtime_ns=frec.mtime_ns,
                root_names=py_roots,
                external_pg_bases=merged,
            )
            st.py_details[idx] = updated
            _register_python_symbols(updated, st)
    if not cumulative:
        return
    promoted = set(cumulative)
    st.all_symbols[:] = [s for s in st.all_symbols if s.file_path not in promoted]
    st.raw_edges[:] = [e for e in st.raw_edges if e.file_path not in promoted]
    for det in st.py_details:
        if det.result.files[0].file_path in promoted:
            st.all_symbols.extend(det.result.symbols)
            st.raw_edges.extend(det.result.edges)


def _ingest_python(
    rel: str, text: str, mtime_ns: int, py_roots: tuple[str, ...], st: RepoState
) -> None:
    det = extract_python_details(rel, text, mtime_ns=mtime_ns, root_names=py_roots)
    st.py_details.append(det)
    st.all_files.extend(det.result.files)
    st.all_symbols.extend(det.result.symbols)
    st.raw_edges.extend(det.result.edges)
    fkey = file_symbol_key(rel)
    st.py_file_keys[rel] = fkey
    st.py_file_key_set.add(fkey)
    if det.star_imports:
        st.py_file_stars[rel] = det.star_imports
    if det.module_name:
        st.py_symbols[det.module_name] = fkey
        st.py_sym_keys.add(fkey)
        ingest_python_facade(det, st)
    for anchor, sym_key in det.doc_anchors.items():
        st.py_anchors[f"{rel}::{anchor}"] = sym_key
    _register_python_symbols(det, st)


def ingest_file_content(
    rel: str, text: str, mtime_ns: int, py_roots: tuple[str, ...], st: RepoState
) -> None:
    lang = detect_language(rel)
    if lang == LanguageKind.PYTHON:
        _ingest_python(rel, text, mtime_ns, py_roots, st)
    elif lang == LanguageKind.RUST:
        det_rs = extract_rust_details(rel, text, mtime_ns=mtime_ns)
        st.rs_details.append(det_rs)
        st.all_files.extend(det_rs.result.files)
        st.all_symbols.extend(det_rs.result.symbols)
        st.raw_edges.extend(det_rs.result.edges)
        ingest_rust_details(rel, det_rs, st.rs_scope)
    elif lang == LanguageKind.MARKDOWN:
        res = extract_markdown_file(rel, text, mtime_ns=mtime_ns)
        st.all_files.extend(res.files)
        st.all_symbols.extend(res.symbols)
        st.raw_edges.extend(res.edges)


def extract_repository(root: Path, *, paths: Sequence[str] | None = None) -> ExtractionResult:
    resolved_root = root.resolve()
    py_roots = detect_python_roots(resolved_root)
    st = new_repo_state(resolved_root)
    for fpath in discover_source_files(resolved_root, include_paths=paths):
        rel = fpath.relative_to(resolved_root).as_posix()
        text = fpath.read_bytes().decode("utf-8", errors="replace")
        ingest_file_content(rel, text, fpath.stat().st_mtime_ns, py_roots, st)
    promote_cross_file_tables(py_roots, st)
    linked = link_edges(st.raw_edges, st)
    linked.extend(emit_ffi_edges(st.rs_details, build_pyi_map(st.py_details)))
    return ExtractionResult(
        files=tuple(st.all_files), symbols=tuple(st.all_symbols), edges=tuple(linked)
    )
