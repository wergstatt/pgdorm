"""Repository linker state, facade resolution, cross-file table promotion, and FFI/doc matching."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from pgdorm.codegraph._extract._py_extract import (
    PythonFileDetails,
    detect_python_roots,
    module_name_for_path,
)
from pgdorm.codegraph._extract._rs_extract import Pyo3Export, RustFileDetails
from pgdorm.codegraph._extract._rs_scope import (
    RustScopeIndex,
    load_crate_deps,
    record_rust_symbol,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    SeedSymbol,
)

MAX_FACADE_DEPTH = 8


def record_api_short_name(
    shorts: dict[str, str | None],
    qualified_name: str,
    name: str,
    symbol_key: str,
    is_exported: bool,
) -> None:
    if not is_exported or name.startswith("_") or not qualified_name.startswith("pgdorm."):
        return
    parts = qualified_name.split(".")
    if any(seg.startswith("_") and seg != "_pgdorm" for seg in parts[1:-1]):
        return
    if name not in shorts:
        shorts[name] = symbol_key
    elif shorts[name] != symbol_key:
        shorts[name] = None


@dataclass(frozen=True, kw_only=True, slots=True)
class RepoState:
    root: Path
    py_roots: tuple[str, ...]
    py_symbols: dict[str, str] = field(default_factory=dict)
    py_sym_keys: set[str] = field(default_factory=set)
    py_modules: dict[str, str] = field(default_factory=dict)
    py_reexports: dict[str, dict[str, str]] = field(default_factory=dict)
    py_star_reexports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    py_exports: dict[str, frozenset[str]] = field(default_factory=dict)
    py_seed_exports: dict[str, set[str]] = field(default_factory=dict)
    py_file_stars: dict[str, tuple[str, ...]] = field(default_factory=dict)
    api_short_names: dict[str, str | None] = field(default_factory=dict)
    pyi_symbols: dict[str, str] = field(default_factory=dict)
    doc_anchors: dict[tuple[str, str], str] = field(default_factory=dict)
    file_symbols: dict[str, str] = field(default_factory=dict)
    file_symbol_names: dict[tuple[str, str], str] = field(default_factory=dict)
    rs_scope: RustScopeIndex = field(default_factory=RustScopeIndex)
    abstract_tables: dict[str, str] = field(default_factory=dict)
    concrete_tables: dict[str, str] = field(default_factory=dict)
    class_bases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    class_files: dict[str, str] = field(default_factory=dict)
    class_schema_override: dict[str, str] = field(default_factory=dict)
    class_is_abstract: set[str] = field(default_factory=set)
    pyo3_class_names: dict[str, str] = field(default_factory=dict)


def new_repo_state(root: Path) -> RepoState:
    resolved = Path(root).resolve()
    return RepoState(
        root=resolved,
        py_roots=detect_python_roots(resolved),
        rs_scope=RustScopeIndex(crate_deps=load_crate_deps(resolved)),
    )


def ingest_python_facade(det: PythonFileDetails, st: RepoState) -> None:
    if not det.module_name:
        return
    if det.reexports:
        st.py_reexports[det.module_name] = dict(det.reexports)
    if det.star_imports:
        st.py_star_reexports[det.module_name] = det.star_imports
    st.py_exports[det.module_name] = det.exported_names


def _register_pyi_symbol(
    st: RepoState,
    *,
    file_path: str,
    kind_id: int,
    name: str,
    qualified_name: str,
    symbol_key: str,
) -> None:
    if not file_path.endswith(".pyi"):
        return
    if kind_id == int(NodeKind.METHOD):
        parts = qualified_name.split(".")
        if len(parts) >= 2:
            st.pyi_symbols[f"{parts[-2]}.{parts[-1]}"] = symbol_key
    elif kind_id in (int(NodeKind.CLASS), int(NodeKind.FUNCTION)):
        st.pyi_symbols[name] = symbol_key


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
    st.class_bases.update(det.class_bases)
    for cls_q in det.class_bases:
        st.class_files[cls_q] = file_path
    st.class_schema_override.update(det.class_schema_override)
    st.class_is_abstract.update(det.class_is_abstract)
    for sym in det.result.symbols:
        _ingest_py_symbol(sym, st, det.exported_names)


def _ingest_py_symbol(sym: ExtractedSymbol, st: RepoState, exported_set: frozenset[str]) -> None:
    st.file_symbols[sym.file_path] = f"file:{sym.file_path}"
    if sym.kind_id == int(NodeKind.FILE):
        if mod := module_name_for_path(sym.file_path, st.py_roots):
            st.py_modules[mod] = sym.symbol_key
        return
    st.py_symbols[sym.qualified_name] = sym.symbol_key
    st.py_sym_keys.add(sym.symbol_key)
    st.file_symbol_names[(sym.file_path, sym.name)] = sym.symbol_key
    record_api_short_name(
        st.api_short_names, sym.qualified_name, sym.name, sym.symbol_key, sym.name in exported_set
    )
    _register_pyi_symbol(
        st,
        file_path=sym.file_path,
        kind_id=sym.kind_id,
        name=sym.name,
        qualified_name=sym.qualified_name,
        symbol_key=sym.symbol_key,
    )
    meta = dict(sym.metadata)
    schema_name = str(meta.get("schema_name", ""))
    if meta.get("is_abstract_table") is True:
        st.abstract_tables[sym.qualified_name] = schema_name
    elif sym.kind_id == int(NodeKind.PG_TABLE):
        st.concrete_tables[sym.qualified_name] = schema_name


def _ingest_py_seed(s: SeedSymbol, st: RepoState) -> None:
    if s.kind_id == int(NodeKind.FILE):
        if mod := module_name_for_path(s.file_path, st.py_roots):
            st.py_modules[mod] = s.symbol_key
        return
    st.py_symbols[s.qualified_name] = s.symbol_key
    st.py_sym_keys.add(s.symbol_key)
    st.file_symbol_names[(s.file_path, s.name)] = s.symbol_key
    if not s.name.startswith("_") and "." in s.qualified_name:
        mod_part = s.qualified_name.rsplit(".", maxsplit=1)[0]
        st.py_seed_exports.setdefault(mod_part, set()).add(s.name)
        record_api_short_name(st.api_short_names, s.qualified_name, s.name, s.symbol_key, True)
    _register_pyi_symbol(
        st,
        file_path=s.file_path,
        kind_id=s.kind_id,
        name=s.name,
        qualified_name=s.qualified_name,
        symbol_key=s.symbol_key,
    )
    if s.is_abstract_table:
        st.abstract_tables[s.qualified_name] = s.schema_name
    elif s.kind_id == int(NodeKind.PG_TABLE):
        st.concrete_tables[s.qualified_name] = s.schema_name


def ingest_seed_symbols(seeds: Sequence[SeedSymbol], st: RepoState) -> None:
    for s in seeds:
        st.file_symbols[s.file_path] = f"file:{s.file_path}"
        if s.language_id == int(LanguageKind.RUST):
            record_rust_symbol(
                st.rs_scope,
                file_path=s.file_path,
                symbol_key=s.symbol_key,
                kind_id=s.kind_id,
                name=s.name,
                qualified_name=s.qualified_name,
            )
        elif s.language_id == int(LanguageKind.PYTHON):
            _ingest_py_seed(s, st)


def star_match(mod: str, name: str, st: RepoState, visited: set[str]) -> str | None:
    if mod in visited:
        return None
    visited.add(mod)
    for sub in st.py_star_reexports.get(mod, ()):
        if sub in st.py_exports:
            if name in st.py_exports[sub]:
                return f"{sub}.{name}"
        elif name in st.py_seed_exports.get(sub, ()):
            return f"{sub}.{name}"
        if (nested := star_match(sub, name, st, visited)) is not None:
            return nested
    return None


def is_star_exported(mod: str, name: str, st: RepoState) -> bool:
    if mod in st.py_exports and name in st.py_exports[mod]:
        return True
    if name in st.py_seed_exports.get(mod, ()):
        return True
    return star_match(mod, name, st, set()) is not None


def _step_facade(qname: str, st: RepoState) -> str | None:
    if "." not in qname:
        return None
    parts = qname.split(".")
    for split_at in range(len(parts) - 1, 0, -1):
        pkg = ".".join(parts[:split_at])
        member = parts[split_at]
        tail = ".".join(parts[split_at + 1 :])
        reexp = st.py_reexports.get(pkg)
        target = reexp.get(member) if reexp else None
        if target is None and pkg in st.py_star_reexports:
            target = star_match(pkg, member, st, set())
        if target is not None:
            return f"{target}.{tail}" if tail else target
    return None


def resolve_py_facade(qname: str, st: RepoState) -> str:
    cur = qname
    visited: set[str] = set()
    for _ in range(MAX_FACADE_DEPTH):
        if cur in st.py_symbols or cur in visited:
            break
        visited.add(cur)
        nxt = _step_facade(cur, st)
        if nxt is None or nxt == cur:
            break
        cur = nxt
    return st.py_symbols.get(cur, f"py:{cur}")


def resolve_py_for_file(raw_target: str, file_path: str, st: RepoState) -> str:
    if "." not in raw_target:
        for mod in st.py_file_stars.get(file_path, ()):
            if is_star_exported(mod, raw_target, st):
                resolved = resolve_py_facade(f"{mod}.{raw_target}", st)
                if resolved in st.py_sym_keys:
                    return resolved
    return resolve_py_facade(raw_target, st)


def _match_table_bases(cls_q: str, bases: tuple[str, ...], st: RepoState) -> tuple[bool, str]:
    cls_fp = st.class_files.get(cls_q, "")
    matched = False
    inherited = ""
    for raw_b in bases:
        resolved_b = resolve_py_for_file(raw_b, cls_fp, st).removeprefix("py:")
        if resolved_b in st.abstract_tables or resolved_b in st.concrete_tables:
            matched = True
            cand = st.abstract_tables.get(resolved_b) or st.concrete_tables.get(resolved_b, "")
            if cand and not inherited:
                inherited = cand
    return matched, inherited


def _promote_symbol(sym: ExtractedSymbol, st: RepoState) -> ExtractedSymbol:
    if sym.language_id != int(LanguageKind.PYTHON) or sym.kind_id != int(NodeKind.CLASS):
        return sym
    meta = dict(sym.metadata)
    if sym.qualified_name in st.concrete_tables:
        schema = st.concrete_tables[sym.qualified_name]
        if schema and "schema_name" not in meta:
            meta.update(schema_name=schema)
        return replace(sym, kind_id=int(NodeKind.PG_TABLE), metadata=tuple(meta.items()))
    if sym.qualified_name in st.abstract_tables:
        schema = st.abstract_tables[sym.qualified_name]
        meta.update(is_abstract_table=True)
        if schema and "schema_name" not in meta:
            meta.update(schema_name=schema)
        return replace(sym, metadata=tuple(meta.items()))
    return sym


def promote_cross_file_tables(
    symbols: list[ExtractedSymbol],
    st: RepoState,
) -> list[ExtractedSymbol]:
    changed = True
    while changed:
        changed = False
        for cls_q, bases in st.class_bases.items():
            matched, inherited = _match_table_bases(cls_q, bases, st)
            if not matched:
                continue
            schema = st.class_schema_override.get(cls_q) or inherited
            target_map = st.abstract_tables if cls_q in st.class_is_abstract else st.concrete_tables
            if cls_q not in target_map or (schema and not target_map[cls_q]):
                target_map[cls_q] = schema
                changed = True
    return [_promote_symbol(sym, st) for sym in symbols]


def _resolve_anchor_in_file(fp: str, anchor: str, st: RepoState) -> str:
    if anchor:
        if (fp, anchor) in st.doc_anchors:
            return st.doc_anchors[(fp, anchor)]
        if (fp, anchor) in st.file_symbol_names:
            return st.file_symbol_names[(fp, anchor)]
    return st.file_symbols[fp]


def resolve_doc_target(raw_target: str, st: RepoState) -> str | None:
    if raw_target.startswith("doc_code:"):
        mod_part, _, anchor = raw_target[len("doc_code:") :].partition("#")
        for fp in (f"examples/{mod_part}.py", f"{mod_part}.py"):
            if fp in st.file_symbols:
                return _resolve_anchor_in_file(fp, anchor, st)
        return None
    if raw_target.startswith("doc_test:"):
        fp, _, anchor = raw_target[len("doc_test:") :].partition("#")
        return _resolve_anchor_in_file(fp, anchor, st) if fp in st.file_symbols else None
    if raw_target.startswith("doc_ref:"):
        name = raw_target[len("doc_ref:") :]
        resolved = resolve_py_facade(f"pgdorm.{name}", st)
        return resolved if resolved in st.py_sym_keys else st.api_short_names.get(name)
    if raw_target.startswith("doc_bare:"):
        return st.api_short_names.get(raw_target[len("doc_bare:") :])
    return raw_target


def _match_pyo3_export(exp: Pyo3Export, st: RepoState) -> str | None:
    if exp.kind == "pymethod":
        owner_py = st.pyo3_class_names.get(exp.owner, exp.owner)
        return st.pyi_symbols.get(f"{owner_py}.{exp.python_name}")
    return st.pyi_symbols.get(exp.python_name)


def emit_ffi_edges(
    rs_details_list: Sequence[RustFileDetails],
    st: RepoState,
    out_edges: list[ExtractedEdge],
) -> None:
    for det in rs_details_list:
        for exp in det.pyo3_exports:
            if exp.kind == "pyclass":
                st.pyo3_class_names[exp.rust_name] = exp.python_name
    for det in rs_details_list:
        fp = det.result.files[0].file_path
        for exp in det.pyo3_exports:
            if (target := _match_pyo3_export(exp, st)) is not None:
                out_edges.append(
                    ExtractedEdge(
                        file_path=fp,
                        source_key=exp.symbol_key,
                        target_key=target,
                        kind_id=int(EdgeKind.FFI_BINDS),
                        provenance_id=int(ProvenanceKind.FFI_ATTR),
                        line=exp.line,
                    )
                )
