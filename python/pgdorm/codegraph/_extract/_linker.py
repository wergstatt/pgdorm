"""Repository discovery, cross-file Python/Rust/Doc linking, and PyO3 FFI edges."""

import fnmatch
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._md_extract import extract_markdown_file
from pgdorm.codegraph._extract._py_extract import (
    PythonFileDetails,
    detect_python_roots,
    extract_python_details,
)
from pgdorm.codegraph._extract._rs_extract import (
    PyO3Export,
    RustFileDetails,
    extract_rust_details,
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
    "discover_source_files",
    "extract_repository",
]

DEFAULT_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".codegraph",
        ".git",
        ".jj",
        ".research",
        ".venv",
        "__pycache__",
        "dist",
        "node_modules",
        "site",
        "target",
    }
)
SOURCE_EXTENSIONS: frozenset[str] = frozenset({".md", ".py", ".pyi", ".rs"})
_EXTRA_DOC_FILES: frozenset[str] = frozenset({"examples/README.md", "tests/README.md"})
_MAX_FACADE_DEPTH = 3


@dataclass(frozen=True, kw_only=True, slots=True)
class _IgnoreRule:
    negated: bool
    dir_only: bool
    anchored: bool
    pattern: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _RepoState:
    py_details: list[PythonFileDetails]
    rs_details: list[RustFileDetails]
    all_files: list[ExtractedFile]
    all_symbols: list[ExtractedSymbol]
    raw_edges: list[ExtractedEdge]
    py_symbols: dict[str, str]
    py_sym_keys: set[str]
    py_reexports: dict[str, dict[str, str]]
    py_file_keys: dict[str, str]
    py_anchors: dict[str, str]
    rs_symbols: dict[str, str]
    rs_modules: dict[str, str]
    api_short_names: dict[str, str]


def _parse_gitignore(root: Path) -> list[_IgnoreRule]:
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    rules: list[_IgnoreRule] = []
    for raw in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        line = line[1:] if negated else line
        dir_only = line.endswith("/")
        line = line[:-1] if dir_only else line
        anchored = line.startswith("/")
        line = line[1:] if anchored else line
        if line:
            rules.append(
                _IgnoreRule(negated=negated, dir_only=dir_only, anchored=anchored, pattern=line)
            )
    return rules


def _rule_matches(rule: _IgnoreRule, rel_posix: str, is_dir: bool) -> bool:
    if rule.dir_only and not is_dir:
        return False
    if rule.anchored or "/" in rule.pattern:
        return fnmatch.fnmatch(rel_posix, rule.pattern)
    return fnmatch.fnmatch(rel_posix.rsplit("/", maxsplit=1)[-1], rule.pattern)


def _is_ignored(rel_posix: str, is_dir: bool, rules: list[_IgnoreRule]) -> bool:
    ignored = False
    for rule in rules:
        if _rule_matches(rule, rel_posix, is_dir):
            ignored = not rule.negated
    return ignored


def _is_wanted_file(rel_posix: str, suffix: str) -> bool:
    if suffix not in SOURCE_EXTENSIONS:
        return False
    if suffix != ".md":
        return True
    return rel_posix.startswith("docs/") or rel_posix in _EXTRA_DOC_FILES


def _kept_children(
    cur_path: Path, dir_names: list[str], root: Path, rules: list[_IgnoreRule]
) -> list[str]:
    return [
        d
        for d in sorted(dir_names)
        if d not in DEFAULT_SKIP_DIRS
        and not _is_ignored((cur_path / d).relative_to(root).as_posix(), True, rules)
    ]


def _walk_dir(base: Path, root: Path, rules: list[_IgnoreRule], out: list[Path]) -> None:
    for cur_dir, dir_names, file_names in os.walk(base):
        cur_path = Path(cur_dir)
        dir_names[:] = _kept_children(cur_path, dir_names, root, rules)
        for fname in sorted(file_names):
            fpath = cur_path / fname
            rel = fpath.relative_to(root).as_posix()
            if _is_wanted_file(rel, fpath.suffix.lower()) and not _is_ignored(rel, False, rules):
                out.append(fpath)


def discover_source_files(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> tuple[Path, ...]:
    resolved_root = root.resolve()
    rules = _parse_gitignore(resolved_root)
    found: list[Path] = []
    if include_paths is None:
        _walk_dir(resolved_root, resolved_root, rules, found)
        return tuple(sorted(dict.fromkeys(found)))
    for raw in include_paths:
        candidate = Path(raw)
        target = (
            candidate.resolve()
            if candidate.is_absolute()
            else (resolved_root / candidate).resolve()
        )
        if not target.is_relative_to(resolved_root):
            continue
        if target.is_file():
            found.append(target)
        elif target.is_dir():
            _walk_dir(target, resolved_root, rules, found)
    return tuple(sorted(dict.fromkeys(found)))


def _resolve_py_facade(
    target: str,
    py_symbols: dict[str, str],
    py_reexports: dict[str, dict[str, str]],
) -> str:
    cur = target
    for _ in range(_MAX_FACADE_DEPTH):
        if cur in py_symbols:
            return py_symbols[cur]
        if "." not in cur:
            break
        pkg, leaf = cur.rsplit(".", maxsplit=1)
        mapped = py_reexports.get(pkg, {}).get(leaf)
        if mapped is None or mapped == cur:
            break
        cur = mapped
    return py_symbols.get(cur, f"py:{cur}")


def _rust_dir_prefix(file_path: str) -> str:
    clean = file_path.replace("\\", "/").removesuffix(".rs")
    parts = [p for p in clean.split("/") if p]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts = parts[:-1]
    return "::".join(parts)


def _resolve_rs_target(
    raw_target: str,
    file_path: str,
    rs_symbols: dict[str, str],
    rs_modules: dict[str, str],
) -> str:
    if raw_target.startswith("crate::"):
        cand = raw_target.removeprefix("crate::")
    elif raw_target.startswith("super::"):
        parent_parts = [p for p in _rust_dir_prefix(file_path).split("::") if p][:-1]
        tail = raw_target.removeprefix("super::")
        cand = "::".join([*parent_parts, tail]) if parent_parts else tail
    elif raw_target.startswith("self::"):
        prefix = _rust_dir_prefix(file_path)
        tail = raw_target.removeprefix("self::")
        cand = f"{prefix}::{tail}" if prefix else tail
    else:
        cand = raw_target
    return rs_symbols.get(cand) or rs_modules.get(cand) or f"rs:{cand}"


def _resolve_doc_code(spec: str, st: _RepoState) -> str | None:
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


def _resolve_doc_target(tgt: str, st: _RepoState) -> str | None:
    if tgt.startswith("doc_code:"):
        return _resolve_doc_code(tgt.removeprefix("doc_code:"), st)
    if tgt.startswith("doc_test:"):
        tpath, _, anchor = tgt.removeprefix("doc_test:").partition("#")
        return (
            st.py_anchors.get(f"{tpath}::{anchor}")
            if anchor and f"{tpath}::{anchor}" in st.py_anchors
            else st.py_file_keys.get(tpath)
        )
    ref = tgt.removeprefix("doc_ref:")
    if f"pgdorm.{ref}" in st.py_symbols:
        return st.py_symbols[f"pgdorm.{ref}"]
    resolved = _resolve_py_facade(f"pgdorm.{ref}", st.py_symbols, st.py_reexports)
    if resolved in st.py_sym_keys:
        return resolved
    return st.api_short_names.get(ref.rsplit(".", maxsplit=1)[-1])


def _build_pyi_map(py_details: list[PythonFileDetails]) -> dict[str, str]:
    stub_map: dict[str, str] = {}
    ordered = sorted(
        py_details,
        key=lambda d: 0 if d.result.files[0].file_path.endswith("_pgdorm.pyi") else 1,
    )
    for det in ordered:
        rel = det.result.files[0].file_path
        if not rel.endswith(".pyi"):
            continue
        mod = det.module_name
        prefix = f"{mod}." if mod else ""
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


def _emit_ffi_edges(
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
            py_target = _lookup_ffi_target(exp, class_renames, pyi_map)
            if py_target is not None:
                edges.append(
                    ExtractedEdge(
                        file_path=rel,
                        source_key=exp.symbol_key,
                        target_key=py_target,
                        kind_id=EdgeKind.FFI_BINDS,
                        provenance_id=ProvenanceKind.FFI_BRIDGE,
                        line=exp.line,
                    )
                )
    return edges


def _link_single_edge(edge: ExtractedEdge, st: _RepoState) -> ExtractedEdge | None:
    tgt = edge.target_key
    if edge.kind_id == EdgeKind.CONTAINS:
        return edge
    if tgt.startswith(("doc_code:", "doc_test:", "doc_ref:")):
        resolved = _resolve_doc_target(tgt, st)
        if resolved is None:
            return None
        tgt = resolved
    elif tgt.startswith("py:"):
        tgt = _resolve_py_facade(tgt.removeprefix("py:"), st.py_symbols, st.py_reexports)
    else:
        tgt = _resolve_rs_target(
            tgt.removeprefix("rs:"), edge.file_path, st.rs_symbols, st.rs_modules
        )
    if tgt == edge.target_key:
        return edge
    return ExtractedEdge(
        file_path=edge.file_path,
        source_key=edge.source_key,
        target_key=tgt,
        kind_id=edge.kind_id,
        provenance_id=edge.provenance_id,
        line=edge.line,
    )


def _ingest_python(
    rel: str, text: str, mtime_ns: int, py_roots: tuple[str, ...], st: _RepoState
) -> None:
    det = extract_python_details(rel, text, mtime_ns=mtime_ns, root_names=py_roots)
    st.py_details.append(det)
    st.all_files.extend(det.result.files)
    st.all_symbols.extend(det.result.symbols)
    st.raw_edges.extend(det.result.edges)
    st.py_file_keys[rel] = file_symbol_key(rel)
    if det.module_name:
        st.py_symbols[det.module_name] = file_symbol_key(rel)
        st.py_sym_keys.add(file_symbol_key(rel))
        if det.reexports:
            st.py_reexports[det.module_name] = det.reexports
    for anchor, sym_key in det.doc_anchors.items():
        st.py_anchors[f"{rel}::{anchor}"] = sym_key
    for sym in det.result.symbols:
        if sym.kind_id != NodeKind.FILE:
            st.py_symbols[sym.qualified_name] = sym.symbol_key
            st.py_sym_keys.add(sym.symbol_key)
            st.api_short_names.setdefault(sym.name, sym.symbol_key)


def _ingest_rust(rel: str, text: str, mtime_ns: int, st: _RepoState) -> None:
    det_rs = extract_rust_details(rel, text, mtime_ns=mtime_ns)
    st.rs_details.append(det_rs)
    st.all_files.extend(det_rs.result.files)
    st.all_symbols.extend(det_rs.result.symbols)
    st.raw_edges.extend(det_rs.result.edges)
    mod_prefix = _rust_dir_prefix(rel)
    if mod_prefix:
        st.rs_modules[mod_prefix] = file_symbol_key(rel)
    for sym in det_rs.result.symbols:
        if sym.kind_id != NodeKind.FILE:
            st.rs_symbols[sym.qualified_name] = sym.symbol_key


def _ingest_file(fpath: Path, root: Path, py_roots: tuple[str, ...], st: _RepoState) -> None:
    rel = fpath.relative_to(root).as_posix()
    text = fpath.read_bytes().decode("utf-8", errors="replace")
    mtime_ns = fpath.stat().st_mtime_ns
    lang = detect_language(fpath)
    if lang == LanguageKind.PYTHON:
        _ingest_python(rel, text, mtime_ns, py_roots, st)
    elif lang == LanguageKind.RUST:
        _ingest_rust(rel, text, mtime_ns, st)
    elif lang == LanguageKind.MARKDOWN:
        res = extract_markdown_file(rel, text, mtime_ns=mtime_ns)
        st.all_files.extend(res.files)
        st.all_symbols.extend(res.symbols)
        st.raw_edges.extend(res.edges)


def extract_repository(root: Path, *, paths: Sequence[str] | None = None) -> ExtractionResult:
    resolved_root = root.resolve()
    py_roots = detect_python_roots(resolved_root)
    st = _RepoState(
        py_details=[], rs_details=[], all_files=[], all_symbols=[], raw_edges=[],
        py_symbols={}, py_sym_keys=set(), py_reexports={}, py_file_keys={}, py_anchors={},
        rs_symbols={}, rs_modules={}, api_short_names={},
    )  # fmt: skip
    for fpath in discover_source_files(resolved_root, include_paths=paths):
        _ingest_file(fpath, resolved_root, py_roots, st)
    linked = [out for edge in st.raw_edges if (out := _link_single_edge(edge, st)) is not None]
    linked.extend(_emit_ffi_edges(st.rs_details, _build_pyi_map(st.py_details)))
    return ExtractionResult(
        files=tuple(st.all_files),
        symbols=tuple(st.all_symbols),
        edges=tuple(linked),
    )
