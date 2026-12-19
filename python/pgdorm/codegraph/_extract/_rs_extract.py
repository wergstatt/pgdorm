"""Pure-Python deterministic Rust lexical, structural, and PyO3 extractor."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.codegraph._extract._rs_lex import (
    collect_use_stmt,
    expand_use_bindings,
    strip_rust_comments_and_strings,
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
    content_hash_sha256,
    file_symbol_key,
)

__all__ = [
    "PyO3Export",
    "RustFileDetails",
    "extract_rust_details",
    "extract_rust_file",
    "strip_rust_comments_and_strings",
]

_RS_KEYWORDS: frozenset[str] = frozenset(
    {
        "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else", "enum",
        "extern", "false", "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod",
        "move", "mut", "pub", "ref", "return", "Self", "self", "static", "struct", "super",
        "trait", "true", "type", "unsafe", "use", "where", "while",
    }
)  # fmt: skip

_ATTR_NAME_RE = re.compile(r'\bname\s*=\s*"([^"]+)"')
_CREATE_EXC_RE = re.compile(r"\bcreate_exception!\s*\(\s*[^,]+,\s*([A-Za-z_]\w*)\s*,")
_MOD_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)\b")
_USE_START_RE = re.compile(r"^(pub(?:\([^)]*\))?\s+)?use\s+(.*)$")
_TYPE_ITEM_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|type)\s+([A-Za-z_]\w*)\b")
_CONST_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:const|static)(?:\s+mut)?\s+([A-Za-z_]\w*)\s*:"
)
_FN_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)\b"
)
_IMPL_RE = re.compile(
    r"^impl(?:<[^>]*>)?\s+(?:([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s+for\s+)?"
    r"([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)"
)
_CALL_RE = re.compile(r"\b((?:[A-Za-z_]\w*::)*[A-Za-z_]\w*)\s*!?\s*\(")

_ITEM_KINDS: dict[str, NodeKind] = {
    "struct": NodeKind.STRUCT,
    "enum": NodeKind.ENUM,
    "trait": NodeKind.TRAIT,
    "type": NodeKind.TYPE_ALIAS,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class PyO3Export:
    kind: str  # "pyclass", "pymethod", "pyfunction", "exception"
    rust_name: str
    python_name: str
    symbol_key: str
    line: int
    owner: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class RustFileDetails:
    result: ExtractionResult
    pyo3_exports: tuple[PyO3Export, ...]
    defined_names: dict[str, str]
    use_imports: tuple[tuple[str, str], ...] = ()
    pub_reexports: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _RsAcc:
    file_path: str
    file_key: str
    module_prefix: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    exports: list[PyO3Export] = field(default_factory=list)
    defined_names: dict[str, str] = field(default_factory=dict)
    use_imports: list[tuple[str, str]] = field(default_factory=list)
    pub_reexports: list[tuple[str, str]] = field(default_factory=list)


def _find_matching_brace_line(lines: list[str], start_idx: int) -> int:
    depth, saw_open = 0, False
    for idx in range(start_idx, len(lines)):
        opens, closes = lines[idx].count("{"), lines[idx].count("}")
        saw_open = saw_open or bool(opens)
        depth += opens - closes
        if (saw_open and depth <= 0) or (not saw_open and ";" in lines[idx]):
            return idx + 1
    return len(lines)


def _collect_attr_lines(raw_lines: list[str], idx: int) -> tuple[str, int]:
    parts = [raw_lines[idx].strip()]
    depth = raw_lines[idx].count("[") - raw_lines[idx].count("]")
    while depth > 0 and idx + 1 < len(raw_lines):
        idx += 1
        parts.append(raw_lines[idx].strip())
        depth += raw_lines[idx].count("[") - raw_lines[idx].count("]")
    return " ".join(parts), idx


def _module_prefix(file_path: str) -> str:
    parts = [p for p in file_path.replace("\\", "/").removesuffix(".rs").split("/") if p]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts = parts[:-1]
    return "::".join(parts)


def _qual(prefix: str, name: str) -> str:
    return f"{prefix}::{name}" if prefix else name


def _edge(
    file_path: str,
    source_key: str,
    target_key: str,
    kind_id: int,
    line: int,
    prov: int = ProvenanceKind.AST,
) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path, source_key=source_key, target_key=target_key,
        kind_id=kind_id, provenance_id=prov, line=line,
    )  # fmt: skip


def _emit_sym(
    acc: _RsAcc,
    kind: NodeKind,
    name: str,
    qname: str,
    sig: str,
    span: tuple[int, int],
    parent_key: str,
) -> str:
    key = f"rs:{qname}"
    start_line, end_line = span
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.file_path, symbol_key=key, kind_id=kind, language_id=LanguageKind.RUST,
            name=name, qualified_name=qname, signature=sig, start_line=start_line,
            end_line=end_line, is_exported=sig.lstrip().startswith("pub"),
        )
    )  # fmt: skip
    acc.edges.append(
        _edge(
            acc.file_path, parent_key, key, EdgeKind.CONTAINS, start_line, ProvenanceKind.STRUCTURAL
        )
    )
    acc.defined_names[name] = key
    return key


def _export(
    kind: str, rust_name: str, python_name: str, symbol_key: str, line: int, owner: str = ""
) -> PyO3Export:
    return PyO3Export(
        kind=kind, rust_name=rust_name, python_name=python_name,
        symbol_key=symbol_key, line=line, owner=owner,
    )  # fmt: skip


def _emit_calls(
    acc: _RsAcc,
    scope_key: str,
    clean_lines: list[str],
    span: tuple[int, int],
    self_owner: str = "",
) -> None:
    start, end = span
    for line_idx in range(start, min(end, len(clean_lines))):
        for match in _CALL_RE.finditer(clean_lines[line_idx]):
            callee = match.group(1)
            leaf = callee.rsplit("::", maxsplit=1)[-1]
            if leaf in _RS_KEYWORDS:
                continue
            if self_owner and callee.startswith("Self::"):
                target = f"rs:{self_owner}::{callee.removeprefix('Self::')}"
            else:
                target = acc.defined_names.get(callee, f"rs:{callee}")
            acc.edges.append(_edge(acc.file_path, scope_key, target, EdgeKind.CALLS, line_idx + 1))


def _handle_attr(
    attr: str, attr_kind: str | None, attr_name: str | None
) -> tuple[str | None, str | None]:
    found = m.group(1) if (m := _ATTR_NAME_RE.search(attr)) else None
    if attr.startswith("#[pyclass"):
        return "pyclass", found
    if attr.startswith("#[pyfunction"):
        return "pyfunction", found or attr_name
    if attr.startswith("#[pymethods"):
        return "pymethods", None
    if attr.startswith("#[pyo3("):
        return attr_kind, found or attr_name
    return attr_kind, attr_name


def _scan_impl_block(
    acc: _RsAcc,
    clean_lines: list[str],
    raw_lines: list[str],
    start_idx: int,
    impl_type: str,
    is_pymethods: bool,
) -> int:
    end_line = _find_matching_brace_line(clean_lines, start_idx)
    owner = impl_type.rsplit("::", maxsplit=1)[-1]
    owner_qname = _qual(acc.module_prefix, owner)
    owner_key = acc.defined_names.get(impl_type, f"rs:{owner_qname}")
    idx, pending_name = start_idx + 1, None
    while idx < end_line:
        raw_s = raw_lines[idx].strip()
        if raw_s.startswith("#["):
            attr, idx = _collect_attr_lines(raw_lines, idx)
            if attr.startswith("#[pyo3(") and (m := _ATTR_NAME_RE.search(attr)):
                pending_name = m.group(1)
            idx += 1
            continue
        clean_s = clean_lines[idx].strip()
        if match := _CONST_RE.match(clean_s):
            name = match.group(1)
            cend = _find_matching_brace_line(clean_lines, idx)
            sig = raw_s.split("=", maxsplit=1)[0].strip().rstrip(";")
            _emit_sym(
                acc,
                NodeKind.VARIABLE,
                name,
                f"{owner_qname}::{name}",
                sig,
                (idx + 1, cend),
                owner_key,
            )
            idx = cend
            continue
        if match := _FN_RE.match(clean_s):
            name = match.group(1)
            fn_end = _find_matching_brace_line(clean_lines, idx)
            sig = raw_s.split("{", maxsplit=1)[0].strip()
            mkey = _emit_sym(
                acc,
                NodeKind.METHOD,
                name,
                f"{owner_qname}::{name}",
                sig,
                (idx + 1, fn_end),
                owner_key,
            )
            _emit_calls(acc, mkey, clean_lines, (idx + 1, fn_end), self_owner=owner_qname)
            if is_pymethods:
                acc.exports.append(
                    _export("pymethod", name, pending_name or name, mkey, idx + 1, owner)
                )
            pending_name = None
            idx = fn_end
            continue
        idx += 1
    return end_line


def _scan_use_item(acc: _RsAcc, clean_lines: list[str], idx: int, is_pub: bool, rest: str) -> int:
    expr, next_idx = collect_use_stmt(clean_lines, idx, rest)
    for local, full in expand_use_bindings(expr):
        acc.use_imports.append((local, full))
        if is_pub:
            acc.pub_reexports.append((local, full))
        acc.edges.append(
            _edge(acc.file_path, acc.file_key, f"rs:{full}", EdgeKind.IMPORTS, idx + 1)
        )
    return next_idx


def _scan_decl_item(
    acc: _RsAcc,
    clean_lines: list[str],
    raw_lines: list[str],
    idx: int,
    attr_kind: str | None,
    attr_name: str | None,
) -> int | None:
    clean_s, raw_s = clean_lines[idx].strip(), raw_lines[idx].strip()
    if match := _TYPE_ITEM_RE.match(clean_s):
        kw, name = match.group(1), match.group(2)
        end_line = _find_matching_brace_line(clean_lines, idx)
        key = _emit_sym(
            acc, _ITEM_KINDS[kw], name, _qual(acc.module_prefix, name),
            raw_s.split("{", maxsplit=1)[0].strip(), (idx + 1, end_line), acc.file_key,
        )  # fmt: skip
        if attr_kind == "pyclass":
            acc.exports.append(_export("pyclass", name, attr_name or name, key, idx + 1))
        return end_line
    if match := _FN_RE.match(clean_s):
        name, end_line = match.group(1), _find_matching_brace_line(clean_lines, idx)
        key = _emit_sym(
            acc, NodeKind.FUNCTION, name, _qual(acc.module_prefix, name),
            raw_s.split("{", maxsplit=1)[0].strip(), (idx + 1, end_line), acc.file_key,
        )  # fmt: skip
        _emit_calls(acc, key, clean_lines, (idx + 1, end_line))
        if attr_kind == "pyfunction":
            acc.exports.append(_export("pyfunction", name, attr_name or name, key, idx + 1))
        return end_line
    if match := _IMPL_RE.match(clean_s):
        trait_name, target_type = match.group(1), match.group(2)
        if trait_name:
            target_key = acc.defined_names.get(
                target_type, f"rs:{_qual(acc.module_prefix, target_type)}"
            )
            acc.edges.append(
                _edge(acc.file_path, target_key, f"rs:{trait_name}", EdgeKind.IMPLEMENTS, idx + 1)
            )
        return _scan_impl_block(
            acc, clean_lines, raw_lines, idx, target_type, attr_kind == "pymethods"
        )
    return None


def _scan_top_item(
    acc: _RsAcc,
    clean_lines: list[str],
    raw_lines: list[str],
    idx: int,
    attr_kind: str | None,
    attr_name: str | None,
) -> int:
    clean_s, raw_s = clean_lines[idx].strip(), raw_lines[idx].strip()
    if match := _USE_START_RE.match(clean_s):
        return _scan_use_item(acc, clean_lines, idx, bool(match.group(1)), match.group(2))
    if match := _MOD_RE.match(clean_s):
        name, end_line = match.group(1), _find_matching_brace_line(clean_lines, idx)
        _emit_sym(
            acc, NodeKind.MODULE, name, _qual(acc.module_prefix, name),
            raw_s.rstrip(";{"), (idx + 1, end_line), acc.file_key,
        )  # fmt: skip
        return idx + 1
    if match := _CONST_RE.match(clean_s):
        name, end_line = match.group(1), _find_matching_brace_line(clean_lines, idx)
        sig = raw_s.split("=", maxsplit=1)[0].strip().rstrip(";")
        _emit_sym(
            acc, NodeKind.VARIABLE, name, _qual(acc.module_prefix, name),
            sig, (idx + 1, end_line), acc.file_key,
        )  # fmt: skip
        return end_line
    decl_end = _scan_decl_item(acc, clean_lines, raw_lines, idx, attr_kind, attr_name)
    return decl_end if decl_end is not None else idx + 1


def extract_rust_details(file_path: str, source_text: str, *, mtime_ns: int = 0) -> RustFileDetails:
    raw_bytes = source_text.encode("utf-8")
    ext_file = ExtractedFile(
        file_path=file_path, language_id=LanguageKind.RUST,
        content_hash=content_hash_sha256(raw_bytes), size_bytes=len(raw_bytes),
        mtime_ns=mtime_ns, source_text=source_text,
    )  # fmt: skip
    fkey, prefix = file_symbol_key(file_path), _module_prefix(file_path)
    raw_lines = source_text.splitlines()
    clean_lines = strip_rust_comments_and_strings(source_text).splitlines()
    file_node = ExtractedSymbol(
        file_path=file_path, symbol_key=fkey, kind_id=NodeKind.FILE, language_id=LanguageKind.RUST,
        name=Path(file_path).name, qualified_name=prefix or file_path, signature="",
        start_line=1, end_line=max(1, len(raw_lines)),
    )  # fmt: skip
    acc = _RsAcc(file_path=file_path, file_key=fkey, module_prefix=prefix, symbols=[file_node])
    for match in _CREATE_EXC_RE.finditer(source_text):
        exc_name = match.group(1)
        line = source_text[: match.start()].count("\n") + 1
        sym_key = _emit_sym(
            acc, NodeKind.CLASS, exc_name, _qual(prefix, exc_name),
            f"create_exception!({exc_name})", (line, line), fkey,
        )  # fmt: skip
        acc.exports.append(_export("exception", exc_name, exc_name, sym_key, line))
    idx, attr_kind, attr_name = 0, None, None
    while idx < len(clean_lines):
        raw_s = raw_lines[idx].strip()
        if not clean_lines[idx].strip():
            idx += 1
            continue
        if raw_s.startswith("#["):
            attr, idx = _collect_attr_lines(raw_lines, idx)
            attr_kind, attr_name = _handle_attr(attr, attr_kind, attr_name)
            idx += 1
            continue
        next_idx = _scan_top_item(acc, clean_lines, raw_lines, idx, attr_kind, attr_name)
        attr_kind, attr_name = None, None
        idx = max(idx + 1, next_idx)
    resolved_edges = [
        _edge(e.file_path, e.source_key, acc.defined_names[e.target_key[3:]], e.kind_id, e.line)
        if e.kind_id == EdgeKind.CALLS
        and e.target_key.startswith("rs:")
        and e.target_key[3:] in acc.defined_names
        else e
        for e in acc.edges
    ]
    return RustFileDetails(
        result=ExtractionResult(
            files=(ext_file,), symbols=tuple(acc.symbols), edges=tuple(resolved_edges)
        ),
        pyo3_exports=tuple(acc.exports),
        defined_names=acc.defined_names,
        use_imports=tuple(acc.use_imports),
        pub_reexports=tuple(acc.pub_reexports),
    )


def extract_rust_file(file_path: str, source_text: str, *, mtime_ns: int = 0) -> ExtractionResult:
    return extract_rust_details(file_path, source_text, mtime_ns=mtime_ns).result
