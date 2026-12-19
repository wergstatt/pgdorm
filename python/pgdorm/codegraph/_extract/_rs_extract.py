"""Pure-Python deterministic Rust lexical, structural, and PyO3 extractor."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.codegraph._extract._rs_lex import strip_rust_comments_and_strings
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
_USE_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);")
_TYPE_ITEM_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|type)\s+([A-Za-z_]\w*)\b")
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


@dataclass(frozen=True, kw_only=True, slots=True)
class _RsAcc:
    file_path: str
    file_key: str
    module_prefix: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    exports: list[PyO3Export] = field(default_factory=list)
    defined_names: dict[str, str] = field(default_factory=dict)


def _find_matching_brace_line(lines: list[str], start_idx: int) -> int:
    depth = 0
    saw_open = False
    for idx in range(start_idx, len(lines)):
        opens = lines[idx].count("{")
        closes = lines[idx].count("}")
        if opens:
            saw_open = True
        depth += opens - closes
        if saw_open and depth <= 0:
            return idx + 1
        if not saw_open and ";" in lines[idx]:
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
    clean = file_path.replace("\\", "/").removesuffix(".rs")
    parts = [p for p in clean.split("/") if p]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts = parts[:-1]
    return "::".join(parts)


def _expand_use_targets(expr: str) -> list[str]:
    text = expr.strip()
    if "{" not in text or "}" not in text:
        return [text.split(" as ")[0].strip()]
    head, rest = text.split("{", maxsplit=1)
    inner = rest.rsplit("}", maxsplit=1)[0]
    prefix = head.strip().rstrip(":")
    targets: list[str] = []
    for item in inner.split(","):
        leaf = item.split(" as ")[0].strip()
        if leaf and leaf != "self":
            targets.append(f"{prefix}::{leaf}" if prefix else leaf)
        elif leaf == "self" and prefix:
            targets.append(prefix)
    return targets


def _qual(prefix: str, name: str) -> str:
    return f"{prefix}::{name}" if prefix else name


def _emit_sym(
    acc: _RsAcc,
    kind: NodeKind,
    name: str,
    qname: str,
    sig: str,
    start_line: int,
    end_line: int,
    parent_key: str,
) -> str:
    key = f"rs:{qname}"
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.file_path,
            symbol_key=key,
            kind_id=kind,
            language_id=LanguageKind.RUST,
            name=name,
            qualified_name=qname,
            signature=sig,
            start_line=start_line,
            end_line=end_line,
            is_exported=sig.lstrip().startswith("pub"),
        )
    )
    acc.edges.append(
        ExtractedEdge(
            file_path=acc.file_path,
            source_key=parent_key,
            target_key=key,
            kind_id=EdgeKind.CONTAINS,
            provenance_id=ProvenanceKind.STRUCTURAL,
            line=start_line,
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


def _edge(
    file_path: str, source_key: str, target_key: str, kind_id: int, line: int
) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path, source_key=source_key, target_key=target_key,
        kind_id=kind_id, provenance_id=ProvenanceKind.AST, line=line,
    )  # fmt: skip


def _emit_calls(acc: _RsAcc, scope_key: str, clean_lines: list[str], start: int, end: int) -> None:
    for line_idx in range(start, min(end, len(clean_lines))):
        for match in _CALL_RE.finditer(clean_lines[line_idx]):
            callee = match.group(1)
            leaf = callee.rsplit("::", maxsplit=1)[-1]
            if leaf in _RS_KEYWORDS:
                continue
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
    owner_qname = _qual(acc.module_prefix, impl_type.rsplit("::", maxsplit=1)[-1])
    owner_key = acc.defined_names.get(impl_type, f"rs:{owner_qname}")
    idx = start_idx + 1
    pending_name: str | None = None
    while idx < end_line:
        raw_s = raw_lines[idx].strip()
        if raw_s.startswith("#["):
            attr, idx = _collect_attr_lines(raw_lines, idx)
            if attr.startswith("#[pyo3(") and (m := _ATTR_NAME_RE.search(attr)):
                pending_name = m.group(1)
            idx += 1
            continue
        clean_s = clean_lines[idx].strip()
        if match := _FN_RE.match(clean_s):
            name = match.group(1)
            fn_end = _find_matching_brace_line(clean_lines, idx)
            sig = raw_s.split("{", maxsplit=1)[0].strip()
            mqname = f"{owner_qname}::{name}"
            mkey = _emit_sym(acc, NodeKind.METHOD, name, mqname, sig, idx + 1, fn_end, owner_key)
            _emit_calls(acc, mkey, clean_lines, idx + 1, fn_end)
            if is_pymethods:
                owner = impl_type.rsplit("::", maxsplit=1)[-1]
                acc.exports.append(
                    _export("pymethod", name, pending_name or name, mkey, idx + 1, owner)
                )
            pending_name = None
            idx = fn_end
            continue
        idx += 1
    return end_line


def _scan_top_item(
    acc: _RsAcc,
    clean_lines: list[str],
    raw_lines: list[str],
    idx: int,
    attr_kind: str | None,
    attr_name: str | None,
) -> int:
    clean_s, raw_s = clean_lines[idx].strip(), raw_lines[idx].strip()
    if match := _USE_RE.match(clean_s):
        for target in _expand_use_targets(match.group(1)):
            acc.edges.append(
                _edge(acc.file_path, acc.file_key, f"rs:{target}", EdgeKind.IMPORTS, idx + 1)
            )
        return idx + 1
    if match := _MOD_RE.match(clean_s):
        name = match.group(1)
        end_line = _find_matching_brace_line(clean_lines, idx)
        _emit_sym(
            acc,
            NodeKind.MODULE,
            name,
            _qual(acc.module_prefix, name),
            raw_s.rstrip(";{"),
            idx + 1,
            end_line,
            acc.file_key,
        )
        return idx + 1
    if match := _TYPE_ITEM_RE.match(clean_s):
        kw, name = match.group(1), match.group(2)
        end_line = _find_matching_brace_line(clean_lines, idx)
        key = _emit_sym(
            acc,
            _ITEM_KINDS[kw],
            name,
            _qual(acc.module_prefix, name),
            raw_s.split("{", maxsplit=1)[0].strip(),
            idx + 1,
            end_line,
            acc.file_key,
        )
        if attr_kind == "pyclass":
            acc.exports.append(_export("pyclass", name, attr_name or name, key, idx + 1))
        return end_line
    if match := _FN_RE.match(clean_s):
        name = match.group(1)
        end_line = _find_matching_brace_line(clean_lines, idx)
        key = _emit_sym(
            acc,
            NodeKind.FUNCTION,
            name,
            _qual(acc.module_prefix, name),
            raw_s.split("{", maxsplit=1)[0].strip(),
            idx + 1,
            end_line,
            acc.file_key,
        )
        _emit_calls(acc, key, clean_lines, idx + 1, end_line)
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
    return idx + 1


def extract_rust_details(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
) -> RustFileDetails:
    raw_bytes = source_text.encode("utf-8")
    ext_file = ExtractedFile(
        file_path=file_path,
        language_id=LanguageKind.RUST,
        content_hash=content_hash_sha256(raw_bytes),
        size_bytes=len(raw_bytes),
        mtime_ns=mtime_ns,
        source_text=source_text,
    )
    fkey = file_symbol_key(file_path)
    prefix = _module_prefix(file_path)
    raw_lines = source_text.splitlines()
    clean_lines = strip_rust_comments_and_strings(source_text).splitlines()
    file_node = ExtractedSymbol(
        file_path=file_path,
        symbol_key=fkey,
        kind_id=NodeKind.FILE,
        language_id=LanguageKind.RUST,
        name=Path(file_path).name,
        qualified_name=prefix or file_path,
        signature="",
        start_line=1,
        end_line=max(1, len(raw_lines)),
    )
    acc = _RsAcc(file_path=file_path, file_key=fkey, module_prefix=prefix, symbols=[file_node])
    for match in _CREATE_EXC_RE.finditer(source_text):
        exc_name = match.group(1)
        line = source_text[: match.start()].count("\n") + 1
        sig = f"create_exception!({exc_name})"
        sym_key = _emit_sym(
            acc, NodeKind.CLASS, exc_name, _qual(prefix, exc_name), sig, line, line, fkey
        )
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
        _edge(
            e.file_path,
            e.source_key,
            acc.defined_names[e.target_key.removeprefix("rs:")],
            e.kind_id,
            e.line,
        )
        if e.kind_id == EdgeKind.CALLS
        and e.target_key.startswith("rs:")
        and e.target_key.removeprefix("rs:") in acc.defined_names
        else e
        for e in acc.edges
    ]
    return RustFileDetails(
        result=ExtractionResult(
            files=(ext_file,), symbols=tuple(acc.symbols), edges=tuple(resolved_edges)
        ),
        pyo3_exports=tuple(acc.exports),
        defined_names=acc.defined_names,
    )


def extract_rust_file(file_path: str, source_text: str, *, mtime_ns: int = 0) -> ExtractionResult:
    return extract_rust_details(file_path, source_text, mtime_ns=mtime_ns).result
