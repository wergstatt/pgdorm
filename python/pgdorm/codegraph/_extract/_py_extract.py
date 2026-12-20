"""Pure-stdlib Python 3.15 AST extractor for `.py` and `.pyi` modules."""

import ast
from dataclasses import dataclass, field, replace
from pathlib import Path

from pgdorm.codegraph._extract._discover import detect_python_roots, module_name_for_path
from pgdorm.codegraph._extract._md_extract import scan_doc_anchors
from pgdorm.codegraph._extract._py_orm_enrich import (
    OrmTableContext,
    extract_pg_column,
    extract_pg_constraints,
    extract_pg_table_meta,
    extract_registry_edges,
)
from pgdorm.codegraph._extract._py_orm_queries import OrmBodyContext, extract_body_orm_edges
from pgdorm.codegraph._extract._py_semantics import (
    classify_type_only_imports,
    compute_cognitive_complexity,
    compute_param_count,
    detect_entrypoint,
    extract_annotation_refs,
    has_property_decorator,
    import_locals_from_stmts,
    is_type_checking_guard,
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
    "PythonFileDetails",
    "detect_python_roots",
    "extract_python_details",
    "extract_python_file",
    "module_name_for_path",
]

_PG_TABLE_BASES: frozenset[str] = frozenset({"Table", "TypeTable"})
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
    type_only_imports: frozenset[str] = frozenset()
    star_imports: list[str] = field(default_factory=list)
    local_kinds: dict[str, int] = field(default_factory=dict)
    local_keys: dict[str, str] = field(default_factory=dict)
    pg_table_bases: set[str] = field(default_factory=set)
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
    *,
    confidence: int = 100,
    detail: str = "",
) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path, source_key=source_key, target_key=target_key,
        kind_id=kind_id, provenance_id=provenance_id, line=line,
        confidence=confidence, detail=detail,
    )  # fmt: skip


def _emit_import(acc: _PyAcc, target: str, line: int, *, local: str = "") -> None:
    if local and local in acc.type_only_imports:
        acc.edges.append(
            _edge(
                acc.file_path,
                acc.file_key,
                f"py:{target}",
                EdgeKind.TYPE_ONLY_IMPORT,
                line,
                ProvenanceKind.TYPE_RESOLVED,
                confidence=85,
            )
        )
        return
    acc.edges.append(_edge(acc.file_path, acc.file_key, f"py:{target}", EdgeKind.IMPORTS, line))


def _record_import(acc: _PyAcc, node: ast.Import, is_init: bool) -> None:
    for alias in node.names:
        target = alias.name
        local = alias.asname or target.split(".")[0]
        acc.aliases[local] = target if alias.asname else local
        if is_init and alias.asname:
            acc.reexports[local] = target
        _emit_import(acc, target, node.lineno, local=local)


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
        _emit_import(acc, full, node.lineno, local=local)


def _qual(module_name: str, name: str) -> str:
    return f"{module_name}.{name}" if module_name else name


def _sig_args(args: ast.arguments) -> str:
    return ast.unparse(args) if args.args or args.kwonlyargs or args.vararg or args.kwarg else ""


@dataclass(frozen=True, kw_only=True, slots=True)
class _SymExtra:
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None


_NO_EXTRA = _SymExtra()


def _record_symbol(
    acc: _PyAcc,
    kind: NodeKind,
    name: str,
    qname: str,
    signature: str,
    node: ast.stmt,
    parent_key: str,
    *,
    extra: _SymExtra = _NO_EXTRA,
) -> str:
    sym_key = f"py:{qname}"
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.file_path, symbol_key=sym_key, kind_id=kind,
            language_id=LanguageKind.PYTHON, name=name, qualified_name=qname,
            signature=signature, start_line=node.lineno,
            end_line=node.end_lineno or node.lineno, is_exported=not name.startswith("_"),
            metadata=extra.metadata, cognitive_complexity=extra.cognitive_complexity,
            param_count=extra.param_count,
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
        if isinstance(stmt, ast.AnnAssign):
            acc.edges.extend(
                extract_annotation_refs(
                    stmt.annotation,
                    file_path=acc.file_path,
                    scope_key=key,
                    aliases=acc.aliases,
                    local_keys=acc.local_keys,
                    seen=set(),
                )
            )
    if is_top:
        acc.edges.extend(
            extract_registry_edges(
                stmt,
                file_path=acc.file_path,
                scope_key=parent_key,
                aliases=acc.aliases,
                local_keys=acc.local_keys,
            )
        )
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


def _emit_calls_and_queries(
    acc: _PyAcc,
    scope_key: str,
    body: list[ast.stmt],
    *,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
) -> None:
    skip_ids: set[int] = set()
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                skip_ids.add(id(node.func))
                _record_call(acc, scope_key, node)
            elif isinstance(node, ast.Attribute):
                skip_ids.add(id(node.value))
    _emit_imported_refs(acc, scope_key, body, skip_ids, set())
    orm_ctx = OrmBodyContext(
        file_path=acc.file_path,
        scope_key=scope_key,
        aliases=acc.aliases,
        local_keys=acc.local_keys,
        local_kinds=acc.local_kinds,
    )
    acc.edges.extend(extract_body_orm_edges(body, ctx=orm_ctx, func_node=func_node))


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


def _emit_func_annotations(
    acc: _PyAcc, scope_key: str, node: ast.FunctionDef | ast.AsyncFunctionDef
) -> None:
    seen: set[str] = set()
    all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    if node.args.vararg is not None:
        all_args.append(node.args.vararg)
    if node.args.kwarg is not None:
        all_args.append(node.args.kwarg)
    for arg in all_args:
        acc.edges.extend(
            extract_annotation_refs(
                arg.annotation,
                file_path=acc.file_path,
                scope_key=scope_key,
                aliases=acc.aliases,
                local_keys=acc.local_keys,
                seen=seen,
            )
        )
    acc.edges.extend(
        extract_annotation_refs(
            node.returns,
            file_path=acc.file_path,
            scope_key=scope_key,
            aliases=acc.aliases,
            local_keys=acc.local_keys,
            seen=seen,
        )
    )


def _is_abstract_table(node: ast.ClassDef) -> bool:
    for kw in node.keywords:
        if kw.arg == "abstract" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
    return False


def _is_pg_table(
    bases: list[str], aliases: dict[str, str], pg_bases: set[str] | None = None
) -> bool:
    extra = pg_bases or set()
    return any(
        b in extra or _is_pgdorm_symbol(_resolve_dotted(b, aliases), _PG_TABLE_BASES) for b in bases
    )


def _callable_kind_and_meta(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    aliases: dict[str, str],
    *,
    is_method: bool,
) -> tuple[NodeKind, tuple[tuple[str, str | int | bool], ...]]:
    meta: list[tuple[str, str | int | bool]] = []
    if is_method and has_property_decorator(node):
        meta.append(("is_property", True))
    ep = detect_entrypoint(node, aliases)
    if ep is not None:
        ep_kind, route_path = ep
        meta.append(("entrypoint_kind", ep_kind))
        if route_path:
            meta.append(("route_path", route_path))
        return NodeKind.ENTRYPOINT, tuple(meta)
    return (NodeKind.METHOD if is_method else NodeKind.FUNCTION), tuple(meta)


def _record_method(
    acc: _PyAcc,
    item: ast.FunctionDef | ast.AsyncFunctionDef,
    cls_key: str,
    qname: str,
    is_pg: bool,
    tbl_ctx: OrmTableContext,
) -> None:
    prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
    msig = f"{prefix} {item.name}({_sig_args(item.args)})"
    mkind, mmeta = _callable_kind_and_meta(item, acc.aliases, is_method=True)
    mkey = _record_symbol(
        acc, mkind, item.name, f"{qname}.{item.name}", msig, item, cls_key,
        extra=_SymExtra(
            metadata=mmeta,
            cognitive_complexity=compute_cognitive_complexity(item),
            param_count=compute_param_count(item.args, is_method=True),
        ),
    )  # fmt: skip
    _emit_func_annotations(acc, mkey, item)
    if is_pg and item.name == "__constraints__":
        c_syms, c_edges = extract_pg_constraints(item, ctx=tbl_ctx)
        acc.symbols.extend(c_syms)
        acc.edges.extend(c_edges)
    _emit_calls_and_queries(acc, mkey, item.body, func_node=item)


def _record_class_body(
    acc: _PyAcc, node: ast.ClassDef, cls_key: str, qname: str, is_pg: bool
) -> None:
    tbl_ctx = OrmTableContext(
        file_path=acc.file_path,
        cls_key=cls_key,
        cls_qname=qname,
        aliases=acc.aliases,
        local_keys=acc.local_keys,
    )
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_method(acc, item, cls_key, qname, is_pg, tbl_ctx)
        elif isinstance(item, ast.AnnAssign) and is_pg:
            col_res = extract_pg_column(item, ctx=tbl_ctx)
            if col_res is not None:
                acc.symbols.append(col_res[0])
                acc.edges.extend(col_res[1])
            else:
                _record_var_assign(acc, item, cls_key, qname)
        elif isinstance(item, (ast.Assign, ast.AnnAssign)):
            _record_var_assign(acc, item, cls_key, qname)


def _record_class(acc: _PyAcc, node: ast.ClassDef) -> None:
    raw_bases = [d for b in node.bases if (d := _attr_dotted(b)) is not None]
    inherits_pg = _is_pg_table(raw_bases, acc.aliases, acc.pg_table_bases)
    is_abstract = inherits_pg and _is_abstract_table(node)
    if inherits_pg:
        acc.pg_table_bases.add(node.name)
    is_pg = inherits_pg and not is_abstract
    kind = NodeKind.PG_TABLE if is_pg else NodeKind.CLASS
    qname = _qual(acc.module_name, node.name)
    base_sig = ", ".join(ast.unparse(b) for b in node.bases)
    sig = f"class {node.name}({base_sig})" if base_sig else f"class {node.name}"
    cls_key = f"py:{qname}"
    tbl_meta: tuple[tuple[str, str | int | bool], ...] = ()
    tbl_edges: list[ExtractedEdge] = []
    if is_pg:
        tbl_meta, tbl_edges = extract_pg_table_meta(node, file_path=acc.file_path, cls_key=cls_key)
    _record_symbol(
        acc, kind, node.name, qname, sig, node, acc.file_key, extra=_SymExtra(metadata=tbl_meta)
    )
    acc.edges.extend(tbl_edges)
    acc.local_keys[node.name] = cls_key
    acc.local_kinds[node.name] = kind
    for base in raw_bases:
        target = acc.local_keys.get(base, f"py:{_resolve_dotted(base, acc.aliases)}")
        acc.edges.append(_edge(acc.file_path, cls_key, target, EdgeKind.EXTENDS, node.lineno))
    _record_class_body(acc, node, cls_key, qname, is_pg)


def _record_func(acc: _PyAcc, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    qname = _qual(acc.module_name, node.name)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    sig = f"{prefix} {node.name}({_sig_args(node.args)})"
    fkind, fmeta = _callable_kind_and_meta(node, acc.aliases, is_method=False)
    fkey = _record_symbol(
        acc, fkind, node.name, qname, sig, node, acc.file_key,
        extra=_SymExtra(
            metadata=fmeta,
            cognitive_complexity=compute_cognitive_complexity(node),
            param_count=compute_param_count(node.args, is_method=False),
        ),
    )  # fmt: skip
    acc.local_keys[node.name] = fkey
    acc.local_kinds[node.name] = fkind
    _emit_func_annotations(acc, fkey, node)
    _emit_calls_and_queries(acc, fkey, node.body, func_node=node)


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


def _record_type_alias(acc: _PyAcc, stmt: ast.TypeAlias) -> None:
    qname = _qual(acc.module_name, stmt.name.id)
    tkey = _record_symbol(
        acc, NodeKind.TYPE_ALIAS, stmt.name.id, qname, ast.unparse(stmt), stmt, acc.file_key
    )
    acc.edges.extend(
        extract_annotation_refs(
            stmt.value,
            file_path=acc.file_path,
            scope_key=tkey,
            aliases=acc.aliases,
            local_keys=acc.local_keys,
            seen=set(),
        )
    )


def _walk_body(acc: _PyAcc, body: list[ast.stmt], is_init: bool) -> _PyAcc:
    for stmt in body:
        if isinstance(stmt, ast.Import):
            _record_import(acc, stmt, is_init)
        elif isinstance(stmt, ast.ImportFrom):
            _record_import_from(acc, stmt, is_init)
        elif isinstance(stmt, ast.If) and is_type_checking_guard(stmt):
            acc = _walk_body(acc, stmt.body, is_init)
        elif isinstance(stmt, ast.ClassDef):
            _record_class(acc, stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_func(acc, stmt)
        elif isinstance(stmt, ast.TypeAlias):
            _record_type_alias(acc, stmt)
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
    imported_locals = import_locals_from_stmts(tree.body)
    type_only = frozenset(classify_type_only_imports(tree, imported_locals))
    acc = _PyAcc(
        file_path=file_path,
        module_name=mod,
        file_key=fkey,
        symbols=[file_node],
        type_only_imports=type_only,
    )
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
