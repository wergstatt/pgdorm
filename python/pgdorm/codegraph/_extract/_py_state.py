"""Accumulator, import, symbol, and scope-bounded call/reference emitters for Python AST."""

import ast
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace

from pgdorm.codegraph._extract._py_orm_enrich import extract_registry_edges
from pgdorm.codegraph._extract._py_orm_queries import OrmBodyContext, extract_body_orm_edges
from pgdorm.codegraph._extract._py_semantics import extract_annotation_refs
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
)

__all__ = [
    "NO_EXTRA",
    "PyAcc",
    "PythonFileDetails",
    "SymExtra",
    "apply_local_imports",
    "assign_targets",
    "attr_dotted",
    "emit_calls_and_queries",
    "emit_func_annotations",
    "is_pgdorm_symbol",
    "iter_direct_stmts",
    "py_edge",
    "qual",
    "record_import",
    "record_import_from",
    "record_symbol",
    "record_var_assign",
    "resolve_dotted",
    "sig_args",
]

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
class PyAcc:
    file_path: str
    module_name: str
    file_key: str
    is_init: bool = False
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
    pg_base_schemas: dict[str, str] = field(default_factory=dict)
    external_pg_bases: dict[str, str] = field(default_factory=dict)
    str_consts: dict[str, str] = field(default_factory=dict)
    explicit_all: set[str] = field(default_factory=set)
    has_all: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SymExtra:
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None
    is_exported: bool | None = None


NO_EXTRA = SymExtra()


def attr_dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def resolve_dotted(dotted: str, aliases: dict[str, str]) -> str:
    head, sep, tail = dotted.partition(".")
    mapped = aliases.get(head)
    if mapped is None:
        return dotted
    return f"{mapped}{sep}{tail}" if sep else mapped


def is_pgdorm_symbol(resolved: str, targets: frozenset[str]) -> bool:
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


def qual(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


def sig_args(args: ast.arguments) -> str:
    return ast.unparse(args) if args.args or args.kwonlyargs or args.vararg or args.kwarg else ""


def py_edge(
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


def _emit_import(
    acc: PyAcc,
    target: str,
    line: int,
    *,
    local: str = "",
    source_key: str | None = None,
) -> None:
    src = source_key if source_key is not None else acc.file_key
    if source_key is None and local and local in acc.type_only_imports:
        acc.edges.append(
            py_edge(
                acc.file_path, src, f"py:{target}", EdgeKind.TYPE_ONLY_IMPORT, line,
                ProvenanceKind.TYPE_RESOLVED, confidence=85,
            )
        )  # fmt: skip
        return
    acc.edges.append(py_edge(acc.file_path, src, f"py:{target}", EdgeKind.IMPORTS, line))


def record_import(
    acc: PyAcc, node: ast.Import, is_init: bool, *, source_key: str | None = None
) -> None:
    for alias in node.names:
        target = alias.name
        local = alias.asname or target.split(".")[0]
        acc.aliases[local] = target if alias.asname else local
        if source_key is None and is_init and alias.asname:
            acc.reexports[local] = target
        _emit_import(acc, target, node.lineno, local=local, source_key=source_key)


def _record_from_alias(
    acc: PyAcc,
    alias: ast.alias,
    *,
    base: str,
    line: int,
    is_init: bool,
    source_key: str | None,
) -> None:
    if alias.name == "*":
        if not base:
            return
        if source_key is None:
            acc.star_imports.append(base)
        _emit_import(acc, base, line, source_key=source_key)
        return
    full = f"{base}.{alias.name}" if base else alias.name
    local = alias.asname or alias.name
    acc.aliases[local] = full
    acc.from_imports.add(local)
    if source_key is None and is_init:
        acc.reexports[local] = full
    _emit_import(acc, full, line, local=local, source_key=source_key)


def record_import_from(
    acc: PyAcc, node: ast.ImportFrom, is_init: bool, *, source_key: str | None = None
) -> None:
    base = (
        _relative_base(acc.module_name, is_init, node.level, node.module)
        if node.level > 0
        else (node.module or "")
    )
    for alias in node.names:
        _record_from_alias(
            acc, alias, base=base, line=node.lineno, is_init=is_init, source_key=source_key
        )


def record_symbol(
    acc: PyAcc,
    kind: NodeKind,
    name: str,
    qname: str,
    signature: str,
    node: ast.stmt,
    parent_key: str,
    *,
    extra: SymExtra = NO_EXTRA,
) -> str:
    sym_key = f"py:{qname}"
    exported = extra.is_exported if extra.is_exported is not None else not name.startswith("_")
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.file_path, symbol_key=sym_key, kind_id=kind,
            language_id=LanguageKind.PYTHON, name=name, qualified_name=qname,
            signature=signature, start_line=node.lineno,
            end_line=node.end_lineno or node.lineno, is_exported=exported,
            metadata=extra.metadata, cognitive_complexity=extra.cognitive_complexity,
            param_count=extra.param_count,
        )
    )  # fmt: skip
    acc.edges.append(
        py_edge(
            acc.file_path, parent_key, sym_key, EdgeKind.CONTAINS, node.lineno,
            ProvenanceKind.STRUCTURAL,
        )
    )  # fmt: skip
    return sym_key


def _extract_all_names(value: ast.expr) -> set[str] | None:
    if not isinstance(value, (ast.List, ast.Tuple)):
        return None
    return {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}


def assign_targets(stmt: ast.Assign | ast.AnnAssign) -> list[ast.Name]:
    raw = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return [t for t in raw if isinstance(t, ast.Name)]


def record_var_assign(
    acc: PyAcc, stmt: ast.Assign | ast.AnnAssign, parent_key: str, prefix: str
) -> PyAcc:
    is_top = parent_key == acc.file_key
    for target in assign_targets(stmt):
        if (
            is_top
            and target.id == "__all__"
            and stmt.value is not None
            and (names := _extract_all_names(stmt.value)) is not None
        ):
            acc.explicit_all.update(names)
            return replace(acc, has_all=True)
        qname = qual(prefix, target.id)
        sig = (
            f"{target.id}: {ast.unparse(stmt.annotation)}"
            if isinstance(stmt, ast.AnnAssign)
            else target.id
        )
        key = record_symbol(acc, NodeKind.VARIABLE, target.id, qname, sig, stmt, parent_key)
        if is_top:
            acc.local_keys[target.id] = key
            acc.local_kinds[target.id] = NodeKind.VARIABLE
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                acc.str_consts[target.id] = stmt.value.value
        if isinstance(stmt, ast.AnnAssign):
            acc.edges.extend(
                extract_annotation_refs(
                    stmt.annotation, file_path=acc.file_path, scope_key=key,
                    aliases=acc.aliases, local_keys=acc.local_keys, seen=set(),
                )
            )  # fmt: skip
    if is_top:
        acc.edges.extend(
            extract_registry_edges(
                stmt, file_path=acc.file_path, scope_key=parent_key,
                aliases=acc.aliases, local_keys=acc.local_keys,
            )
        )  # fmt: skip
    return acc


def iter_direct_stmts(stmts: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield statements inside a scope without descending into nested def/class bodies."""
    for stmt in stmts:
        yield stmt
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.stmt):
                yield from iter_direct_stmts((child,))
            elif isinstance(child, (ast.ExceptHandler, ast.match_case)):
                yield from iter_direct_stmts(child.body)


def _iter_scope_nodes(stmts: Sequence[ast.stmt]) -> Iterator[ast.AST]:
    stack: list[ast.AST] = list(reversed(stmts))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(reversed(node.decorator_list))
            continue
        if isinstance(node, ast.ClassDef):
            stack.extend(reversed(node.decorator_list))
            stack.extend(reversed(node.bases))
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(node))))


def apply_local_imports(acc: PyAcc, scope_key: str, body: Sequence[ast.stmt]) -> PyAcc:
    """Record function-scoped `import`/`from` statements into a child accumulator."""
    local_imports = [
        s for s in iter_direct_stmts(body) if isinstance(s, (ast.Import, ast.ImportFrom))
    ]
    if not local_imports:
        return acc
    scoped = replace(acc, aliases=dict(acc.aliases), from_imports=set(acc.from_imports))
    for stmt in local_imports:
        if isinstance(stmt, ast.Import):
            record_import(scoped, stmt, acc.is_init, source_key=scope_key)
        else:
            record_import_from(scoped, stmt, acc.is_init, source_key=scope_key)
    return scoped


def _record_call(acc: PyAcc, scope_key: str, node: ast.Call) -> None:
    dotted = attr_dotted(node.func)
    if dotted is None:
        return
    resolved = resolve_dotted(dotted, acc.aliases)
    target_key = acc.local_keys.get(dotted, f"py:{resolved}")
    kind = (
        EdgeKind.INSTANTIATES
        if acc.local_kinds.get(dotted) in (NodeKind.CLASS, NodeKind.PG_TABLE)
        else EdgeKind.CALLS
    )
    acc.edges.append(py_edge(acc.file_path, scope_key, target_key, kind, node.lineno))


def _emit_imported_refs(
    acc: PyAcc, scope_key: str, body: Sequence[ast.stmt], skip_ids: set[int]
) -> None:
    if not acc.from_imports:
        return
    seen_refs: set[str] = set()
    for node in _iter_scope_nodes(body):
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
                py_edge(
                    acc.file_path, scope_key, f"py:{acc.aliases[node.id]}",
                    EdgeKind.REFERENCES, node.lineno,
                )
            )  # fmt: skip


def emit_calls_and_queries(
    acc: PyAcc,
    scope_key: str,
    body: list[ast.stmt],
    *,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
) -> None:
    skip_ids: set[int] = set()
    for node in _iter_scope_nodes(body):
        if isinstance(node, ast.Call):
            skip_ids.add(id(node.func))
            _record_call(acc, scope_key, node)
        elif isinstance(node, ast.Attribute):
            skip_ids.add(id(node.value))
    _emit_imported_refs(acc, scope_key, body, skip_ids)
    orm_ctx = OrmBodyContext(
        file_path=acc.file_path,
        scope_key=scope_key,
        aliases=acc.aliases,
        local_keys=acc.local_keys,
        local_kinds=acc.local_kinds,
    )
    acc.edges.extend(extract_body_orm_edges(body, ctx=orm_ctx, func_node=func_node))


def emit_func_annotations(
    acc: PyAcc, scope_key: str, node: ast.FunctionDef | ast.AsyncFunctionDef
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
                arg.annotation, file_path=acc.file_path, scope_key=scope_key,
                aliases=acc.aliases, local_keys=acc.local_keys, seen=seen,
            )
        )  # fmt: skip
    acc.edges.extend(
        extract_annotation_refs(
            node.returns, file_path=acc.file_path, scope_key=scope_key,
            aliases=acc.aliases, local_keys=acc.local_keys, seen=seen,
        )
    )  # fmt: skip
