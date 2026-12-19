"""Pure-stdlib Python 3.15 AST extractor for `.py` and `.pyi` modules."""

import ast
from dataclasses import dataclass, field, replace
from pathlib import Path

from pgdorm.codegraph._extract._discover import detect_python_roots, module_name_for_path
from pgdorm.codegraph._extract._md_extract import scan_doc_anchors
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


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonFileDetails:
    result: ExtractionResult
    module_name: str
    aliases: dict[str, str]
    reexports: dict[str, str]
    exported_names: frozenset[str]
    doc_anchors: dict[str, str]
    star_imports: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class _PyAcc:
    file_path: str
    module_name: str
    file_key: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    reexports: dict[str, str] = field(default_factory=dict)
    from_imports: set[str] = field(default_factory=set)
    star_imports: list[str] = field(default_factory=list)
    local_kinds: dict[str, int] = field(default_factory=dict)
    local_keys: dict[str, str] = field(default_factory=dict)
    explicit_all: set[str] = field(default_factory=set)
    has_all: bool = False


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
    if "." not in resolved:
        return False
    prefix, leaf = resolved.rsplit(".", maxsplit=1)
    return leaf in targets and (
        prefix == _PG_MODULE_SUFFIX or prefix.startswith(f"{_PG_MODULE_SUFFIX}.")
    )


def _relative_base(module_name: str, is_init: bool, level: int, mod: str | None) -> str:
    parts = module_name.split(".") if module_name else []
    up = level - 1 if is_init else level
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


def _emit_import(acc: _PyAcc, target: str, line: int) -> None:
    acc.edges.append(_edge(acc.file_path, acc.file_key, f"py:{target}", EdgeKind.IMPORTS, line))


def _record_import(acc: _PyAcc, node: ast.Import, is_init: bool) -> None:
    for alias in node.names:
        target = alias.name
        local = alias.asname or target.split(".")[0]
        acc.aliases[local] = target if alias.asname else local
        if is_init and alias.asname:
            acc.reexports[local] = target
        _emit_import(acc, target, node.lineno)


def _record_import_from(acc: _PyAcc, node: ast.ImportFrom, is_init: bool) -> None:
    base = (
        _relative_base(acc.module_name, is_init, node.level, node.module)
        if node.level > 0
        else (node.module or "")
    )
    for alias in node.names:
        if alias.name == "*":
            if base:
                acc.star_imports.append(base)
                _emit_import(acc, base, node.lineno)
            continue
        full = f"{base}.{alias.name}" if base else alias.name
        local = alias.asname or alias.name
        acc.aliases[local] = full
        acc.from_imports.add(local)
        if is_init:
            acc.reexports[local] = full
        _emit_import(acc, full, node.lineno)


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


def _assign_targets(stmt: ast.Assign | ast.AnnAssign) -> list[ast.Name]:
    raw = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return [t for t in raw if isinstance(t, ast.Name)]


def _record_var_assign(
    acc: _PyAcc, stmt: ast.Assign | ast.AnnAssign, parent_key: str, prefix: str
) -> _PyAcc:
    is_top = parent_key == acc.file_key
    for target in _assign_targets(stmt):
        if (
            is_top
            and target.id == "__all__"
            and stmt.value is not None
            and (names := _extract_all_names(stmt.value)) is not None
        ):
            acc.explicit_all.update(names)
            return replace(acc, has_all=True)
        qname = _qual(prefix, target.id)
        sig = (
            f"{target.id}: {ast.unparse(stmt.annotation)}"
            if isinstance(stmt, ast.AnnAssign)
            else target.id
        )
        key = _record_symbol(acc, NodeKind.VARIABLE, target.id, qname, sig, stmt, parent_key)
        if is_top:
            acc.local_keys[target.id] = key
            acc.local_kinds[target.id] = NodeKind.VARIABLE
    return acc


def _record_call(acc: _PyAcc, scope_key: str, node: ast.Call) -> None:
    dotted = _attr_dotted(node.func)
    if dotted is None:
        return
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


def _emit_calls_and_queries(acc: _PyAcc, scope_key: str, body: list[ast.stmt]) -> None:
    skip_ids: set[int] = set()
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                skip_ids.add(id(node.func))
                _record_call(acc, scope_key, node)
            elif isinstance(node, ast.Attribute):
                skip_ids.add(id(node.value))
    _emit_imported_refs(acc, scope_key, body, skip_ids, set())


def _emit_imported_refs(
    acc: _PyAcc, scope_key: str, body: list[ast.stmt], skip_ids: set[int], seen_refs: set[str]
) -> None:
    if not acc.from_imports:
        return
    for stmt in body:
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in skip_ids
                and node.id in acc.from_imports
                and node.id not in acc.local_keys
                and node.id not in seen_refs
            ):
                seen_refs.add(node.id)
                acc.edges.append(
                    _edge(
                        acc.file_path,
                        scope_key,
                        f"py:{acc.aliases[node.id]}",
                        EdgeKind.REFERENCES,
                        node.lineno,
                    )
                )


def _emit_table_queries(acc: _PyAcc, scope_key: str, call: ast.Call) -> None:
    for arg in call.args:
        if (dotted := _attr_dotted(arg)) is None:
            continue
        target = acc.local_keys.get(dotted, f"py:{_resolve_dotted(dotted, acc.aliases)}")
        acc.edges.append(
            _edge(acc.file_path, scope_key, target, EdgeKind.QUERIES_TABLE, call.lineno)
        )


def _is_pg_table(bases: list[str], aliases: dict[str, str]) -> bool:
    return any(_is_pgdorm_symbol(_resolve_dotted(b, aliases), _PG_TABLE_BASES) for b in bases)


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
        target = acc.local_keys.get(base, f"py:{_resolve_dotted(base, acc.aliases)}")
        acc.edges.append(_edge(acc.file_path, cls_key, target, EdgeKind.EXTENDS, node.lineno))
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
            msig = f"{prefix} {item.name}({_sig_args(item.args)})"
            mkey = _record_symbol(
                acc, NodeKind.METHOD, item.name, f"{qname}.{item.name}", msig, item, cls_key
            )
            _emit_calls_and_queries(acc, mkey, item.body)
        elif isinstance(item, (ast.Assign, ast.AnnAssign)):
            _record_var_assign(acc, item, cls_key, qname)


def _record_func(acc: _PyAcc, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    qname = _qual(acc.module_name, node.name)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    sig = f"{prefix} {node.name}({_sig_args(node.args)})"
    fkey = _record_symbol(acc, NodeKind.FUNCTION, node.name, qname, sig, node, acc.file_key)
    acc.local_keys[node.name] = fkey
    acc.local_kinds[node.name] = NodeKind.FUNCTION
    _emit_calls_and_queries(acc, fkey, node.body)


def _prescan_declarations(acc: _PyAcc, body: list[ast.stmt]) -> None:
    """Pass 1: seed module-level declarations so forward calls resolve within the file."""
    for stmt in body:
        kind: NodeKind | None = None
        names: list[str] = []
        if isinstance(stmt, ast.ClassDef):
            kind, names = NodeKind.CLASS, [stmt.name]
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind, names = NodeKind.FUNCTION, [stmt.name]
        elif isinstance(stmt, ast.TypeAlias):
            kind, names = NodeKind.TYPE_ALIAS, [stmt.name.id]
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            kind = NodeKind.VARIABLE
            names = [t.id for t in _assign_targets(stmt) if t.id != "__all__"]
        if kind is not None:
            for name in names:
                acc.local_keys[name] = f"py:{_qual(acc.module_name, name)}"
                acc.local_kinds[name] = kind


def _walk_body(acc: _PyAcc, body: list[ast.stmt], is_init: bool) -> _PyAcc:
    for stmt in body:
        if isinstance(stmt, ast.Import):
            _record_import(acc, stmt, is_init)
        elif isinstance(stmt, ast.ImportFrom):
            _record_import_from(acc, stmt, is_init)
        elif isinstance(stmt, ast.ClassDef):
            _record_class(acc, stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_func(acc, stmt)
        elif isinstance(stmt, ast.TypeAlias):
            qname = _qual(acc.module_name, stmt.name.id)
            _record_symbol(
                acc, NodeKind.TYPE_ALIAS, stmt.name.id, qname, ast.unparse(stmt), stmt, acc.file_key
            )
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            acc = _record_var_assign(acc, stmt, acc.file_key, acc.module_name)
    return acc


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
    is_init = Path(file_path).name in ("__init__.py", "__init__.pyi")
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
            module_name=mod, aliases={}, reexports={}, exported_names=frozenset(), doc_anchors={},
        )  # fmt: skip
    acc = _PyAcc(file_path=file_path, module_name=mod, file_key=fkey, symbols=[file_node])
    _prescan_declarations(acc, tree.body)
    acc = _walk_body(acc, tree.body, is_init)
    non_decl = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    _emit_calls_and_queries(acc, fkey, [s for s in tree.body if not isinstance(s, non_decl)])
    exported = (
        frozenset(acc.explicit_all)
        if acc.has_all
        else frozenset(n for n in acc.local_keys if not n.startswith("_"))
    )
    res = ExtractionResult(files=(ext_file,), symbols=tuple(acc.symbols), edges=tuple(acc.edges))
    return PythonFileDetails(
        result=res, module_name=mod, aliases=acc.aliases, reexports=acc.reexports,
        exported_names=exported, doc_anchors=scan_doc_anchors(source_text, fkey, acc.symbols),
        star_imports=tuple(acc.star_imports),
    )  # fmt: skip


def extract_python_file(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
    module_name: str | None = None,
    root_names: tuple[str, ...] = (),
) -> ExtractionResult:
    return extract_python_details(
        file_path, source_text, mtime_ns=mtime_ns, module_name=module_name, root_names=root_names
    ).result
