"""Cross-file Python/Markdown linker and two-phase incremental extractor."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from pgdorm.codegraph._extract._discover import scan_changed_files
from pgdorm.codegraph._extract._md_extract import (
    extract_markdown_file,
    record_api_short_name,
    resolve_doc_ref_target,
)
from pgdorm.codegraph._extract._py_constraints import (
    promote_cross_file_table_symbols,
    record_sql_table,
)
from pgdorm.codegraph._extract._py_extract import (
    PythonFileDetails,
    detect_python_roots,
    extract_python_details,
    module_name_for_path,
)
from pgdorm.codegraph._extract._py_imports import resolve_fixture_target, resolve_pg_target
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExistingFileMeta,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    IncrementalExtractionResult,
    LanguageKind,
    NodeKind,
    RepoState,
    SeedSymbol,
    detect_language,
)

MAX_FACADE_DEPTH = 8
_PY_LINKED_EDGES: frozenset[int] = frozenset(
    int(e)
    for e in (
        EdgeKind.IMPORTS,
        EdgeKind.TYPE_ONLY_IMPORT,
        EdgeKind.CALLS,
        EdgeKind.EXTENDS,
        EdgeKind.INSTANTIATES,
        EdgeKind.REFERENCES,
        EdgeKind.READS_TABLE,
        EdgeKind.WRITES_TABLE,
        EdgeKind.READS_COLUMN,
        EdgeKind.WRITES_COLUMN,
        EdgeKind.FK_REFERENCES,
        EdgeKind.REGISTERS_IN,
    )
)


def _record_unique_method(methods: dict[str, str | None], name: str, symbol_key: str) -> None:
    if name.startswith("__") and name.endswith("__"):
        return
    if name not in methods:
        methods[name] = symbol_key
    elif methods[name] != symbol_key:
        methods[name] = None


def new_repo_state(root: Path) -> RepoState:
    resolved = Path(root).resolve()
    return RepoState(root=resolved, py_roots=detect_python_roots(resolved))


def ingest_python_facade(det: PythonFileDetails, st: RepoState) -> None:
    if not det.module_name:
        return
    if det.reexports:
        st.py_reexports[det.module_name] = dict(det.reexports)
    if det.star_imports:
        st.py_star_reexports[det.module_name] = det.star_imports
    st.py_exports[det.module_name] = det.exported_names


def _register_common_py_sym(
    st: RepoState,
    *,
    file_path: str,
    symbol_key: str,
    kind_id: int,
    name: str,
    qualified_name: str,
    schema_name: str,
    is_abstract_table: bool,
) -> bool:
    st.file_symbols[file_path] = f"file:{file_path}"
    if kind_id == int(NodeKind.FILE):
        if mod := module_name_for_path(file_path, st.py_roots):
            st.py_modules[mod] = symbol_key
        return False
    st.py_symbols[qualified_name] = symbol_key
    st.py_sym_keys.add(symbol_key)
    st.file_symbol_names[(file_path, name)] = symbol_key
    if kind_id == int(NodeKind.METHOD):
        _record_unique_method(st.unique_methods, name, symbol_key)
    if is_abstract_table:
        st.abstract_tables[qualified_name] = schema_name
    elif kind_id == int(NodeKind.PG_TABLE):
        st.concrete_tables[qualified_name] = schema_name
        record_sql_table(st.pg_table_by_sql_name, name, schema_name, symbol_key)
    return True


def ingest_py_details(det: PythonFileDetails, st: RepoState) -> None:
    file_path = det.result.files[0].file_path
    if file_path.endswith("__init__.py"):
        ingest_python_facade(det, st)
    elif det.module_name:
        st.py_exports[det.module_name] = det.exported_names
    if det.star_imports:
        st.py_file_stars[file_path] = det.star_imports
    for anchor, _, sym_key in det.doc_anchors:
        st.doc_anchors[(file_path, anchor)] = sym_key
    for fix_name, sym_key in det.fixtures.items():
        st.py_fixtures[(file_path, fix_name)] = sym_key
    st.class_bases.update(det.class_bases)
    for cls_q in det.class_bases:
        st.class_files[cls_q] = file_path
    st.class_schema_override.update(det.class_schema_override)
    st.class_is_abstract.update(det.class_is_abstract)
    for sym in det.result.symbols:
        meta = dict(sym.metadata)
        kept = _register_common_py_sym(
            st,
            file_path=sym.file_path,
            symbol_key=sym.symbol_key,
            kind_id=sym.kind_id,
            name=sym.name,
            qualified_name=sym.qualified_name,
            schema_name=str(meta.get("schema_name", "")),
            is_abstract_table=meta.get("is_abstract_table") is True,
        )
        if kept:
            record_api_short_name(
                st.api_short_names,
                sym.qualified_name,
                sym.name,
                sym.symbol_key,
                sym.name in det.exported_names,
            )


def ingest_seed_symbols(seeds: Sequence[SeedSymbol], st: RepoState) -> None:
    for s in seeds:
        st.file_symbols[s.file_path] = f"file:{s.file_path}"
        if s.language_id != int(LanguageKind.PYTHON):
            continue
        kept = _register_common_py_sym(
            st,
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            name=s.name,
            qualified_name=s.qualified_name,
            schema_name=s.schema_name,
            is_abstract_table=s.is_abstract_table,
        )
        if not kept:
            continue
        if s.is_fixture:
            st.py_fixtures[(s.file_path, s.name)] = s.symbol_key
        if not s.name.startswith("_") and "." in s.qualified_name:
            mod_part = s.qualified_name.rsplit(".", maxsplit=1)[0]
            st.py_seed_exports.setdefault(mod_part, set()).add(s.name)
            record_api_short_name(st.api_short_names, s.qualified_name, s.name, s.symbol_key, True)


def _star_match(mod: str, name: str, st: RepoState, visited: set[str]) -> str | None:
    if mod in visited:
        return None
    visited.add(mod)
    for sub in st.py_star_reexports.get(mod, ()):
        if sub in st.py_exports:
            if name in st.py_exports[sub]:
                return f"{sub}.{name}"
        elif name in st.py_seed_exports.get(sub, ()):
            return f"{sub}.{name}"
        if (nested := _star_match(sub, name, st, visited)) is not None:
            return nested
    return None


def _is_star_exported(mod: str, name: str, st: RepoState) -> bool:
    if (mod in st.py_exports and name in st.py_exports[mod]) or (
        name in st.py_seed_exports.get(mod, ())
    ):
        return True
    return _star_match(mod, name, st, set()) is not None


def _step_facade(qname: str, st: RepoState) -> str | None:
    if "." not in qname:
        return None
    parts = qname.split(".")
    for split_at in range(len(parts) - 1, 0, -1):
        pkg, member, tail = (
            ".".join(parts[:split_at]),
            parts[split_at],
            ".".join(parts[split_at + 1 :]),
        )
        reexp = st.py_reexports.get(pkg)
        target = reexp.get(member) if reexp else None
        if target is None and pkg in st.py_star_reexports:
            target = _star_match(pkg, member, st, set())
        if target is not None:
            return f"{target}.{tail}" if tail else target
    return None


def _step_base_frontier(
    frontier: list[str], method_name: str, seen: set[str], st: RepoState
) -> tuple[str | None, list[str]]:
    nxt: list[str] = []
    for cur in frontier:
        fp = st.class_files.get(cur, "")
        for raw_b in st.class_bases.get(cur, ()):
            base_q = _resolve_py_for_file(raw_b, fp, st).removeprefix("py:")
            if base_q in seen:
                continue
            seen.add(base_q)
            if (hit := st.py_symbols.get(f"{base_q}.{method_name}")) is not None:
                return hit, []
            nxt.append(base_q)
    return None, nxt


def _resolve_inherited_method(qname: str, st: RepoState) -> str | None:
    if "." not in qname:
        return None
    cls_q, method_name = qname.rsplit(".", maxsplit=1)
    frontier, seen = [cls_q], {cls_q}
    for _ in range(4):
        hit, frontier = _step_base_frontier(frontier, method_name, seen, st)
        if hit is not None or not frontier:
            return hit
    return None


def _resolve_py_facade(qname: str, st: RepoState) -> str:
    cur, visited = qname, set[str]()
    for _ in range(MAX_FACADE_DEPTH):
        if cur in st.py_symbols or cur in visited:
            break
        visited.add(cur)
        nxt = _step_facade(cur, st)
        if nxt is None or nxt == cur:
            break
        cur = nxt
    if cur in st.py_symbols:
        return st.py_symbols[cur]
    return _resolve_inherited_method(cur, st) or f"py:{cur}"


def _resolve_py_for_file(raw_target: str, file_path: str, st: RepoState) -> str:
    if "." not in raw_target:
        for mod in st.py_file_stars.get(file_path, ()):
            if _is_star_exported(mod, raw_target, st):
                resolved = _resolve_py_facade(f"{mod}.{raw_target}", st)
                if resolved in st.py_sym_keys:
                    return resolved
    return _resolve_py_facade(raw_target, st)


def promote_cross_file_tables(
    symbols: list[ExtractedSymbol], st: RepoState
) -> list[ExtractedSymbol]:
    return promote_cross_file_table_symbols(symbols, st, _resolve_py_for_file)


def resolve_doc_target(raw_target: str, st: RepoState) -> str | None:
    return resolve_doc_ref_target(
        raw_target,
        file_symbols=st.file_symbols,
        doc_anchors=st.doc_anchors,
        file_symbol_names=st.file_symbol_names,
        api_short_names=st.api_short_names,
        py_sym_keys=st.py_sym_keys,
        resolve_facade=lambda q: _resolve_py_facade(q, st),
    )


def _resolve_special_target(
    edge: ExtractedEdge, st: RepoState
) -> tuple[bool, ExtractedEdge | None]:
    tgt = edge.target_key
    if tgt.startswith("py_method:"):
        hit = st.unique_methods.get(tgt.removeprefix("py_method:"))
    elif tgt.startswith("py_fixture:"):
        hit = resolve_fixture_target(edge.file_path, tgt.removeprefix("py_fixture:"), st)
    elif tgt.startswith(("pg_table:", "pg_col:")):
        hit = resolve_pg_target(tgt, st)
    else:
        return False, edge
    return True, (replace(edge, target_key=hit) if hit is not None else None)


def _link_py_edge(edge: ExtractedEdge, st: RepoState) -> ExtractedEdge | None:
    handled, resolved = _resolve_special_target(edge, st)
    if handled:
        return resolved
    new_src, new_tgt = edge.source_key, edge.target_key
    if new_src.startswith("py:") and edge.kind_id == int(EdgeKind.REGISTERS_IN):
        new_src = _resolve_py_for_file(new_src[3:], edge.file_path, st)
    if new_tgt.startswith("py:"):
        new_tgt = _resolve_py_for_file(new_tgt[3:], edge.file_path, st)
        if edge.kind_id == int(EdgeKind.REFERENCES) and (
            new_tgt.removeprefix("py:") in st.py_modules or new_tgt.startswith("file:")
        ):
            return None
    if new_src == edge.source_key and new_tgt == edge.target_key:
        return edge
    return replace(edge, source_key=new_src, target_key=new_tgt)


def _link_single_edge(edge: ExtractedEdge, st: RepoState) -> ExtractedEdge | None:
    if edge.kind_id == int(EdgeKind.DOCUMENTS):
        resolved = resolve_doc_target(edge.target_key, st)
        return replace(edge, target_key=resolved) if resolved is not None else None
    if edge.kind_id in _PY_LINKED_EDGES:
        return _link_py_edge(edge, st)
    return edge


def _load_unchanged_facades(
    root: Path, present_paths: frozenset[str], changed_paths: set[str], st: RepoState
) -> None:
    for rel in sorted(
        fp for fp in present_paths if fp.endswith("__init__.py") and fp not in changed_paths
    ):
        try:
            src = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        ingest_python_facade(extract_python_details(rel, src, root_names=st.py_roots), st)


def _extract_entries(
    entries: Sequence[tuple[str, Path, int, int, str]], st: RepoState
) -> tuple[list[ExtractedFile], list[ExtractedSymbol], list[ExtractedEdge]]:
    files, symbols, raw_edges = (
        list[ExtractedFile](),
        list[ExtractedSymbol](),
        list[ExtractedEdge](),
    )
    for rel, _, _, mtime_ns, text in entries:
        lang = detect_language(rel)
        if lang == LanguageKind.PYTHON:
            det = extract_python_details(rel, text, root_names=st.py_roots, mtime_ns=mtime_ns)
            ingest_py_details(det, st)
            res = det.result
        elif lang == LanguageKind.MARKDOWN:
            res = extract_markdown_file(rel, text, mtime_ns=mtime_ns)
        else:
            continue
        files.extend(res.files)
        symbols.extend(res.symbols)
        raw_edges.extend(res.edges)
    return files, symbols, raw_edges


def _finalize_extraction(
    symbols: list[ExtractedSymbol], raw_edges: list[ExtractedEdge], st: RepoState
) -> tuple[tuple[ExtractedSymbol, ...], tuple[ExtractedEdge, ...]]:
    promoted = promote_cross_file_tables(symbols, st)
    linked = tuple(out for e in raw_edges if (out := _link_single_edge(e, st)) is not None)
    return tuple(promoted), linked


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
    _load_unchanged_facades(st.root, present_paths, {rel for rel, _, _, _, _ in changed}, st)
    files, symbols, raw_edges = _extract_entries(changed, st)
    promoted, linked = _finalize_extraction(symbols, raw_edges, st)
    return IncrementalExtractionResult(
        present_paths=present_paths,
        changed_files=tuple(files),
        symbols=promoted,
        edges=linked,
        unchanged_count=unchanged_count,
    )


def extract_incremental(
    root: Path,
    *,
    existing_files: Mapping[str, ExistingFileMeta],
    seed_symbols: Sequence[SeedSymbol] = (),
    paths: Sequence[str] | None = None,
    disk_stats: Mapping[str, tuple[int, int]] | None = None,
) -> IncrementalExtractionResult:
    present, changed, unchanged = scan_changed_files(
        root, existing_files, paths=paths, disk_stats=disk_stats
    )
    return extract_changed_files(
        root,
        present_paths=present,
        changed=changed,
        unchanged_count=unchanged,
        seed_symbols=seed_symbols,
    )


def extract_repository(root: Path, *, paths: Sequence[str] | None = None) -> ExtractionResult:
    st = new_repo_state(root)
    _, entries, _ = scan_changed_files(st.root, {}, paths=paths)
    files, symbols, raw_edges = _extract_entries(entries, st)
    promoted, linked = _finalize_extraction(symbols, raw_edges, st)
    return ExtractionResult(files=tuple(files), symbols=promoted, edges=linked)


__all__ = [
    "RepoState",
    "extract_changed_files",
    "extract_incremental",
    "extract_repository",
    "ingest_py_details",
    "ingest_python_facade",
    "ingest_seed_symbols",
    "new_repo_state",
    "promote_cross_file_tables",
    "record_api_short_name",
    "resolve_doc_target",
    "scan_changed_files",
]
