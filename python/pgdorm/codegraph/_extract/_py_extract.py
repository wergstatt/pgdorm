"""Pure-stdlib Python 3.15 AST extractor for `.py` and `.pyi` modules."""

import ast
import re
import tomllib
from dataclasses import dataclass, field, replace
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

__all__ = [
    "PythonFileDetails",
    "detect_python_roots",
    "extract_python_details",
    "extract_python_file",
    "module_name_for_path",
]

_PG_TABLE_BASES: frozenset[str] = frozenset({"Table", "TypeTable"})
_PG_QUERY_FUNCS: frozenset[str] = frozenset({"select", "insert", "update", "delete", "merge"})
_PG_MODULE_SUFFIX = "pgdorm"
_DOC_ANCHOR_RE = re.compile(r"#\s*---\s*doc:([A-Za-z0-9_.-]+)\s*---")


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonFileDetails:
    result: ExtractionResult
    module_name: str
    aliases: dict[str, str]
    reexports: dict[str, str]
    exported_names: frozenset[str]
    doc_anchors: dict[str, str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _PyAcc:
    file_path: str
    module_name: str
    file_key: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    reexports: dict[str, str] = field(default_factory=dict)
    local_kinds: dict[str, int] = field(default_factory=dict)
    local_keys: dict[str, str] = field(default_factory=dict)
    explicit_all: set[str] = field(default_factory=set)
    has_all: bool = False


def _add_str_paths(target: list[str], value: object) -> None:
    if isinstance(value, str) and value:
        target.append(value.strip("/"))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item:
                target.append(item.strip("/"))


def _get_table(data: dict[str, object], *keys: str) -> dict[str, object]:
    cur: object = data
    for key in keys:
        if not isinstance(cur, dict):
            return {}
        cur = cur.get(key)
    return cur if isinstance(cur, dict) else {}


def detect_python_roots(root: Path) -> tuple[str, ...]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return ()
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return ()
    roots: list[str] = []
    _add_str_paths(roots, _get_table(data, "tool", "maturin").get("python-source"))
    _add_str_paths(roots, _get_table(data, "tool", "pyright").get("extraPaths"))
    _add_str_paths(roots, _get_table(data, "tool", "pytest", "ini_options").get("pythonpath"))
    _add_str_paths(roots, _get_table(data, "tool", "setuptools", "packages", "find").get("where"))
    return tuple(dict.fromkeys(r for r in roots if r))


def module_name_for_path(file_path: str, roots: tuple[str, ...] = ()) -> str:
    rel = file_path.replace("\\", "/").lstrip("/")
    for root in sorted(roots, key=len, reverse=True):
        prefix = f"{root}/"
        if rel.startswith(prefix):
            rel = rel[len(prefix) :]
            break
    for suffix in (".pyi", ".py"):
        if rel.endswith(suffix):
            rel = rel[: -len(suffix)]
            break
    parts = [p for p in rel.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _attr_dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _resolve_dotted(dotted: str, aliases: dict[str, str]) -> str:
    head, sep, tail = dotted.partition(".")
    mapped = aliases.get(head)
    if mapped is None:
        return dotted
    return f"{mapped}{sep}{tail}" if sep else mapped


def _is_pgdorm_symbol(resolved: str, targets: frozenset[str]) -> bool:
    leaf = resolved.rsplit(".", maxsplit=1)[-1]
    if leaf not in targets:
        return False
    if "." not in resolved:
        return False
    prefix = resolved.rsplit(".", maxsplit=1)[0]
    return prefix == _PG_MODULE_SUFFIX or prefix.startswith(f"{_PG_MODULE_SUFFIX}.")


def _relative_base(module_name: str, is_package_init: bool, level: int, mod: str | None) -> str:
    parts = module_name.split(".") if module_name else []
    up = level - 1 if is_package_init else level
    if up > 0:
        parts = parts[:-up] if up <= len(parts) else []
    if mod:
        parts.extend(mod.split("."))
    return ".".join(parts)


def _edge(
    file_path: str,
    source_key: str,
    target_key: str,
    kind_id: int,
    line: int,
    provenance_id: int = ProvenanceKind.AST,
) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path, source_key=source_key, target_key=target_key,
        kind_id=kind_id, provenance_id=provenance_id, line=line,
    )  # fmt: skip


def _record_import(acc: _PyAcc, node: ast.Import) -> None:
    for alias in node.names:
        target = alias.name
        local = alias.asname or target.split(".")[0]
        acc.aliases[local] = target if alias.asname else local
        acc.edges.append(
            _edge(acc.file_path, acc.file_key, f"py:{target}", EdgeKind.IMPORTS, node.lineno)
        )


def _record_import_from(acc: _PyAcc, node: ast.ImportFrom, is_init: bool) -> None:
    base = (
        _relative_base(acc.module_name, is_init, node.level, node.module)
        if node.level > 0
        else (node.module or "")
    )
    for alias in node.names:
        if alias.name == "*":
            if base:
                acc.edges.append(
                    _edge(acc.file_path, acc.file_key, f"py:{base}", EdgeKind.IMPORTS, node.lineno)
                )
            continue
        full = f"{base}.{alias.name}" if base else alias.name
        local = alias.asname or alias.name
        acc.aliases[local] = full
        if is_init:
            acc.reexports[local] = full
        acc.edges.append(
            _edge(acc.file_path, acc.file_key, f"py:{full}", EdgeKind.IMPORTS, node.lineno)
        )


def _qual(module_name: str, name: str) -> str:
    return f"{module_name}.{name}" if module_name else name


def _sig_args(args: ast.arguments) -> str:
    return ast.unparse(args) if args.args or args.kwonlyargs or args.vararg or args.kwarg else ""


def _record_symbol(
    acc: _PyAcc,
    kind: NodeKind,
    name: str,
    qname: str,
    signature: str,
    node: ast.stmt,
    parent_key: str,
) -> str:
    sym_key = f"py:{qname}"
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.file_path, symbol_key=sym_key, kind_id=kind,
            language_id=LanguageKind.PYTHON, name=name, qualified_name=qname,
            signature=signature, start_line=node.lineno,
            end_line=node.end_lineno or node.lineno, is_exported=not name.startswith("_"),
        )
    )  # fmt: skip
    acc.edges.append(
        _edge(
            acc.file_path,
            parent_key,
            sym_key,
            EdgeKind.CONTAINS,
            node.lineno,
            ProvenanceKind.STRUCTURAL,
        )
    )
    return sym_key


def _extract_all_names(value: ast.expr) -> set[str] | None:
    if not isinstance(value, (ast.List, ast.Tuple)):
        return None
    return {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}


def _record_var_assign(acc: _PyAcc, stmt: ast.Assign | ast.AnnAssign) -> _PyAcc:
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    for target in targets:
        if not isinstance(target, ast.Name):
            continue
        if target.id == "__all__" and stmt.value is not None:
            names = _extract_all_names(stmt.value)
            if names is not None:
                acc.explicit_all.update(names)
                return replace(acc, has_all=True)
        qname = _qual(acc.module_name, target.id)
        sig = (
            f"{target.id}: {ast.unparse(stmt.annotation)}"
            if isinstance(stmt, ast.AnnAssign)
            else target.id
        )
        key = _record_symbol(acc, NodeKind.VARIABLE, target.id, qname, sig, stmt, acc.file_key)
        acc.local_keys[target.id] = key
        acc.local_kinds[target.id] = NodeKind.VARIABLE
    return acc


def _emit_calls_and_queries(acc: _PyAcc, scope_key: str, body: list[ast.stmt]) -> None:
    for stmt in body:
        for node in ast.walk(stmt):
            if not isinstance(node, ast.Call):
                continue
            dotted = _attr_dotted(node.func)
            if dotted is None:
                continue
            resolved = _resolve_dotted(dotted, acc.aliases)
            target_key = acc.local_keys.get(dotted, f"py:{resolved}")
            kind = (
                EdgeKind.INSTANTIATES
                if acc.local_kinds.get(dotted) in (NodeKind.CLASS, NodeKind.PG_TABLE)
                else EdgeKind.CALLS
            )
            acc.edges.append(_edge(acc.file_path, scope_key, target_key, kind, node.lineno))
            if _is_pgdorm_symbol(resolved, _PG_QUERY_FUNCS):
                _emit_table_queries(acc, scope_key, node)


def _emit_table_queries(acc: _PyAcc, scope_key: str, call: ast.Call) -> None:
    for arg in call.args:
        dotted = _attr_dotted(arg)
        if dotted is None:
            continue
        target = acc.local_keys.get(dotted, f"py:{_resolve_dotted(dotted, acc.aliases)}")
        acc.edges.append(
            _edge(acc.file_path, scope_key, target, EdgeKind.QUERIES_TABLE, call.lineno)
        )


def _is_pg_table(bases: list[str], aliases: dict[str, str]) -> bool:
    for base in bases:
        resolved = _resolve_dotted(base, aliases)
        if _is_pgdorm_symbol(resolved, _PG_TABLE_BASES):
            return True
    return False


def _record_class(acc: _PyAcc, node: ast.ClassDef) -> None:
    raw_bases = [d for b in node.bases if (d := _attr_dotted(b)) is not None]
    kind = NodeKind.PG_TABLE if _is_pg_table(raw_bases, acc.aliases) else NodeKind.CLASS
    qname = _qual(acc.module_name, node.name)
    base_sig = ", ".join(ast.unparse(b) for b in node.bases)
    sig = f"class {node.name}({base_sig})" if base_sig else f"class {node.name}"
    cls_key = _record_symbol(acc, kind, node.name, qname, sig, node, acc.file_key)
    acc.local_keys[node.name] = cls_key
    acc.local_kinds[node.name] = kind
    for base in raw_bases:
        resolved = _resolve_dotted(base, acc.aliases)
        target = acc.local_keys.get(base, f"py:{resolved}")
        acc.edges.append(_edge(acc.file_path, cls_key, target, EdgeKind.EXTENDS, node.lineno))
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mqname = f"{qname}.{item.name}"
            prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
            msig = f"{prefix} {item.name}({_sig_args(item.args)})"
            mkey = _record_symbol(acc, NodeKind.METHOD, item.name, mqname, msig, item, cls_key)
            _emit_calls_and_queries(acc, mkey, item.body)


def _record_func(acc: _PyAcc, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    qname = _qual(acc.module_name, node.name)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    sig = f"{prefix} {node.name}({_sig_args(node.args)})"
    fkey = _record_symbol(acc, NodeKind.FUNCTION, node.name, qname, sig, node, acc.file_key)
    acc.local_keys[node.name] = fkey
    acc.local_kinds[node.name] = NodeKind.FUNCTION
    _emit_calls_and_queries(acc, fkey, node.body)


def _walk_body(acc: _PyAcc, body: list[ast.stmt], is_init: bool) -> _PyAcc:
    for stmt in body:
        if isinstance(stmt, ast.Import):
            _record_import(acc, stmt)
        elif isinstance(stmt, ast.ImportFrom):
            _record_import_from(acc, stmt, is_init)
        elif isinstance(stmt, ast.ClassDef):
            _record_class(acc, stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_func(acc, stmt)
        elif isinstance(stmt, ast.TypeAlias):
            qname = _qual(acc.module_name, stmt.name.id)
            sig = ast.unparse(stmt)
            _record_symbol(acc, NodeKind.TYPE_ALIAS, stmt.name.id, qname, sig, stmt, acc.file_key)
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            acc = _record_var_assign(acc, stmt)
    return acc


def _scan_doc_anchors(
    source_text: str, fkey: str, symbols: list[ExtractedSymbol]
) -> dict[str, str]:
    anchors: dict[str, str] = {}
    for line_no, line in enumerate(source_text.splitlines(), start=1):
        match = _DOC_ANCHOR_RE.search(line)
        if match is None:
            continue
        name = match.group(1)
        target = fkey
        for sym in symbols:
            if sym.kind_id != NodeKind.FILE and sym.start_line <= line_no <= sym.end_line:
                target = sym.symbol_key
        anchors[name] = target
    return anchors


def extract_python_details(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
    module_name: str | None = None,
    root_names: tuple[str, ...] = (),
) -> PythonFileDetails:
    raw = source_text.encode("utf-8")
    mod = module_name if module_name is not None else module_name_for_path(file_path, root_names)
    is_init = file_path.replace("\\", "/").endswith(
        ("/__init__.py", "/__init__.pyi", "__init__.py", "__init__.pyi")
    )
    ext_file = ExtractedFile(
        file_path=file_path, language_id=LanguageKind.PYTHON,
        content_hash=content_hash_sha256(raw), size_bytes=len(raw),
        mtime_ns=mtime_ns, source_text=source_text,
    )  # fmt: skip
    fkey = file_symbol_key(file_path)
    file_node = ExtractedSymbol(
        file_path=file_path, symbol_key=fkey, kind_id=NodeKind.FILE,
        language_id=LanguageKind.PYTHON, name=Path(file_path).name,
        qualified_name=mod or file_path, signature="", start_line=1,
        end_line=max(1, source_text.count("\n") + 1),
    )  # fmt: skip
    try:
        tree = ast.parse(source_text, filename=file_path)
    except SyntaxError, ValueError:
        return PythonFileDetails(
            result=ExtractionResult(files=(ext_file,), symbols=(file_node,), edges=()),
            module_name=mod,
            aliases={},
            reexports={},
            exported_names=frozenset(),
            doc_anchors={},
        )
    acc = _PyAcc(file_path=file_path, module_name=mod, file_key=fkey, symbols=[file_node])
    # Two-pass class/function declaration order keeps forward refs clean; emit top-level calls too.
    acc = _walk_body(acc, tree.body, is_init)
    non_decl = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    top_stmts = [s for s in tree.body if not isinstance(s, non_decl)]
    _emit_calls_and_queries(acc, fkey, top_stmts)
    exported = (
        frozenset(acc.explicit_all)
        if acc.has_all
        else frozenset(n for n in acc.local_keys if not n.startswith("_"))
    )
    return PythonFileDetails(
        result=ExtractionResult(
            files=(ext_file,),
            symbols=tuple(acc.symbols),
            edges=tuple(acc.edges),
        ),
        module_name=mod,
        aliases=acc.aliases,
        reexports=acc.reexports,
        exported_names=exported,
        doc_anchors=_scan_doc_anchors(source_text, fkey, acc.symbols),
    )


def extract_python_file(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
    module_name: str | None = None,
    root_names: tuple[str, ...] = (),
) -> ExtractionResult:
    return extract_python_details(
        file_path,
        source_text,
        mtime_ns=mtime_ns,
        module_name=module_name,
        root_names=root_names,
    ).result
