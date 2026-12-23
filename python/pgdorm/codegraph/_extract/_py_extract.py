"""Pure-stdlib Python 3.15 AST extractor for `.py` and `.pyi` modules."""

import ast
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from pgdorm.codegraph._extract._discover import detect_python_roots, module_name_for_path
from pgdorm.codegraph._extract._md_extract import scan_doc_anchors
from pgdorm.codegraph._extract._py_orm_cols import extract_pg_column
from pgdorm.codegraph._extract._py_orm_enrich import (
    OrmTableContext,
    extract_pg_constraints,
    extract_pg_table_meta,
    extract_table_schema,
)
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
from pgdorm.codegraph._extract._py_state import (
    PyAcc,
    PythonFileDetails,
    SymExtra,
    apply_local_imports,
    assign_targets,
    attr_dotted,
    emit_calls_and_queries,
    emit_func_annotations,
    is_pgdorm_symbol,
    iter_direct_stmts,
    py_edge,
    qual,
    record_import,
    record_import_from,
    record_symbol,
    record_var_assign,
    resolve_dotted,
    sig_args,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedFile,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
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


def _is_abstract_table(node: ast.ClassDef) -> bool:
    for kw in node.keywords:
        if kw.arg == "abstract" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
    return False


def _resolve_pg_base(raw_bases: list[str], acc: PyAcc) -> tuple[bool, str]:
    inherits_pg = False
    inherited_schema = ""
    for base in raw_bases:
        resolved = resolve_dotted(base, acc.aliases)
        if base in acc.pg_table_bases:
            inherits_pg = True
            inherited_schema = inherited_schema or acc.pg_base_schemas.get(base, "")
        elif is_pgdorm_symbol(resolved, _PG_TABLE_BASES):
            inherits_pg = True
        elif resolved in acc.external_pg_bases:
            inherits_pg = True
            inherited_schema = inherited_schema or acc.external_pg_bases[resolved]
    return inherits_pg, inherited_schema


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


def _seed_nested_callables(
    acc: PyAcc,
    parent_qname: str,
    nested_defs: list[ast.FunctionDef | ast.AsyncFunctionDef],
) -> PyAcc:
    if not nested_defs:
        return acc
    child_keys = dict(acc.local_keys)
    child_kinds = dict(acc.local_kinds)
    for fn in nested_defs:
        child_keys[fn.name] = f"py:{qual(parent_qname, fn.name)}"
        child_kinds[fn.name] = NodeKind.FUNCTION
    return replace(acc, local_keys=child_keys, local_kinds=child_kinds)


def _record_callable(
    acc: PyAcc,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    parent_key: str,
    parent_qname: str,
    is_method: bool,
    is_nested: bool = False,
) -> str:
    qname = qual(parent_qname, node.name)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    sig = f"{prefix} {node.name}({sig_args(node.args)})"
    fkind, fmeta = _callable_kind_and_meta(node, acc.aliases, is_method=is_method)
    fkey = record_symbol(
        acc, fkind, node.name, qname, sig, node, parent_key,
        extra=SymExtra(
            metadata=fmeta,
            cognitive_complexity=compute_cognitive_complexity(node),
            param_count=compute_param_count(node.args, is_method=is_method),
            is_exported=False if is_nested else not node.name.startswith("_"),
        ),
    )  # fmt: skip
    if not is_method and not is_nested:
        acc.local_keys[node.name] = fkey
        acc.local_kinds[node.name] = fkind
    body_acc = apply_local_imports(acc, fkey, node.body)
    nested_defs = [
        s
        for s in iter_direct_stmts(node.body)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    scoped_acc = _seed_nested_callables(body_acc, qname, nested_defs)
    emit_func_annotations(scoped_acc, fkey, node)
    emit_calls_and_queries(scoped_acc, fkey, node.body, func_node=node)
    for child_fn in nested_defs:
        _record_callable(
            scoped_acc,
            child_fn,
            parent_key=fkey,
            parent_qname=qname,
            is_method=False,
            is_nested=True,
        )
    return fkey


def _record_class_body(
    acc: PyAcc, node: ast.ClassDef, cls_key: str, qname: str, is_pg: bool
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
            _record_callable(acc, item, parent_key=cls_key, parent_qname=qname, is_method=True)
            if is_pg and item.name == "__constraints__":
                c_syms, c_edges = extract_pg_constraints(item, ctx=tbl_ctx)
                acc.symbols.extend(c_syms)
                acc.edges.extend(c_edges)
        elif isinstance(item, ast.AnnAssign) and is_pg:
            col_res = extract_pg_column(item, ctx=tbl_ctx)
            if col_res is not None:
                acc.symbols.append(col_res[0])
                acc.edges.extend(col_res[1])
            else:
                record_var_assign(acc, item, cls_key, qname)
        elif isinstance(item, (ast.Assign, ast.AnnAssign)):
            record_var_assign(acc, item, cls_key, qname)


def _record_class(acc: PyAcc, node: ast.ClassDef) -> None:
    raw_bases = [d for b in node.bases if (d := attr_dotted(b)) is not None]
    inherits_pg, inherited_schema = _resolve_pg_base(raw_bases, acc)
    is_abstract = inherits_pg and _is_abstract_table(node)
    schema = ""
    if inherits_pg:
        acc.pg_table_bases.add(node.name)
        schema = extract_table_schema(
            node, str_consts=acc.str_consts, inherited_schema=inherited_schema
        )
        if schema:
            acc.pg_base_schemas[node.name] = schema
    is_pg = inherits_pg and not is_abstract
    kind = NodeKind.PG_TABLE if is_pg else NodeKind.CLASS
    qname = qual(acc.module_name, node.name)
    base_sig = ", ".join(ast.unparse(b) for b in node.bases)
    sig = f"class {node.name}({base_sig})" if base_sig else f"class {node.name}"
    cls_key = f"py:{qname}"
    tbl_meta: tuple[tuple[str, str | int | bool], ...] = ()
    tbl_edges: list[ExtractedEdge] = []
    if is_pg:
        tbl_meta, tbl_edges = extract_pg_table_meta(
            node,
            file_path=acc.file_path,
            cls_key=cls_key,
            str_consts=acc.str_consts,
            inherited_schema=inherited_schema,
        )
    elif is_abstract:
        abs_meta: list[tuple[str, str | int | bool]] = [("is_abstract_table", True)]
        if schema:
            abs_meta.append(("schema_name", schema))
        tbl_meta = tuple(abs_meta)
    record_symbol(
        acc, kind, node.name, qname, sig, node, acc.file_key, extra=SymExtra(metadata=tbl_meta)
    )
    acc.edges.extend(tbl_edges)
    acc.local_keys[node.name] = cls_key
    acc.local_kinds[node.name] = kind
    for base in raw_bases:
        target = acc.local_keys.get(base, f"py:{resolve_dotted(base, acc.aliases)}")
        acc.edges.append(py_edge(acc.file_path, cls_key, target, EdgeKind.EXTENDS, node.lineno))
    _record_class_body(acc, node, cls_key, qname, is_pg)


def _prescan_declarations(acc: PyAcc, body: list[ast.stmt]) -> None:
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
            names = [t.id for t in assign_targets(stmt) if t.id != "__all__"]
        if kind is not None:
            for name in names:
                acc.local_keys[name] = f"py:{qual(acc.module_name, name)}"
                acc.local_kinds[name] = kind


def _record_type_alias(acc: PyAcc, stmt: ast.TypeAlias) -> None:
    qname = qual(acc.module_name, stmt.name.id)
    tkey = record_symbol(
        acc, NodeKind.TYPE_ALIAS, stmt.name.id, qname, ast.unparse(stmt), stmt, acc.file_key
    )
    acc.edges.extend(
        extract_annotation_refs(
            stmt.value, file_path=acc.file_path, scope_key=tkey,
            aliases=acc.aliases, local_keys=acc.local_keys, seen=set(),
        )
    )  # fmt: skip


def _walk_body(acc: PyAcc, body: list[ast.stmt], is_init: bool) -> PyAcc:
    for stmt in body:
        if isinstance(stmt, ast.Import):
            record_import(acc, stmt, is_init)
        elif isinstance(stmt, ast.ImportFrom):
            record_import_from(acc, stmt, is_init)
        elif isinstance(stmt, ast.If) and is_type_checking_guard(stmt):
            acc = _walk_body(acc, stmt.body, is_init)
        elif isinstance(stmt, ast.ClassDef):
            _record_class(acc, stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_callable(
                acc, stmt, parent_key=acc.file_key, parent_qname=acc.module_name, is_method=False
            )
        elif isinstance(stmt, ast.TypeAlias):
            _record_type_alias(acc, stmt)
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            acc = record_var_assign(acc, stmt, acc.file_key, acc.module_name)
    return acc


def extract_python_details(
    file_path: str,
    source_text: str,
    *,
    mtime_ns: int = 0,
    module_name: str | None = None,
    root_names: tuple[str, ...] = (),
    external_pg_bases: Mapping[str, str] | None = None,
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
    acc = PyAcc(
        file_path=file_path,
        module_name=mod,
        file_key=fkey,
        is_init=is_init,
        symbols=[file_node],
        type_only_imports=type_only,
        external_pg_bases=dict(external_pg_bases) if external_pg_bases else {},
    )
    _prescan_declarations(acc, tree.body)
    acc = _walk_body(acc, tree.body, is_init)
    non_decl = (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    emit_calls_and_queries(acc, fkey, [s for s in tree.body if not isinstance(s, non_decl)])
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
