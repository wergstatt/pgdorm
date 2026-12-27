"""Python module/class/function AST walkers."""

import ast
from collections.abc import Sequence
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._py_calls import extract_function_body_edges
from pgdorm.codegraph._extract._py_constraints import walk_migration_op_calls
from pgdorm.codegraph._extract._py_imports import (
    ImportCtx,
    child_statement_blocks,
    collect_fixture_param_edges,
    collect_type_ref_edges,
    process_dynamic_import_stmt,
    process_import_stmt,
)
from pgdorm.codegraph._extract._py_orm import (
    PyExtractEnv,
    extract_candidate_columns,
    extract_registry_assign,
    extract_table_class_orm,
    qual_key,
)
from pgdorm.codegraph._extract._py_semantics import (
    _attr_dotted,
    _resolve_dotted,
    compute_cognitive_complexity,
    count_params,
    fn_metadata_and_kind,
    format_class_sig,
    format_fn_sig,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PyModuleAcc:
    env: PyExtractEnv
    file_key: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    exported_auto: set[str] = field(default_factory=set)
    class_bases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    class_schema_override: dict[str, str] = field(default_factory=dict)
    class_is_abstract: set[str] = field(default_factory=set)
    base_schemas: dict[str, str] = field(default_factory=dict)
    fixtures: dict[str, str] = field(default_factory=dict)


def _emit_contains(acc: PyModuleAcc, source_key: str, target_key: str, line: int) -> None:
    acc.edges.append(
        ExtractedEdge(
            file_path=acc.env.file_path,
            source_key=source_key,
            target_key=target_key,
            kind_id=int(EdgeKind.CONTAINS),
            line=line,
        )
    )


def emit_type_refs(
    ann_nodes: Sequence[ast.expr | None],
    *,
    acc: PyModuleAcc,
    source_key: str,
    aliases: dict[str, str],
) -> None:
    acc.edges.extend(
        collect_type_ref_edges(
            ann_nodes,
            file_path=acc.env.file_path,
            source_key=source_key,
            aliases=aliases,
            local_symbols=acc.env.local_symbols,
        )
    )


def _collect_fn_body_imports(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    acc: PyModuleAcc,
    sym_key: str,
    local_aliases: dict[str, str],
) -> None:
    imp_ctx = ImportCtx(
        file_path=acc.env.file_path,
        module_name=acc.env.module_name,
        is_init=acc.env.file_path.endswith("__init__.py"),
        source_key=sym_key,
        aliases=local_aliases,
        reexports=None,
        star_imports=None,
        edges=acc.edges,
    )
    for stmt in fn.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            process_import_stmt(stmt, imp_ctx)
        else:
            process_dynamic_import_stmt(stmt, imp_ctx)


def extract_fn_and_nested(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    acc: PyModuleAcc,
    parent_key: str,
    prefix_parts: tuple[str, ...],
    is_method: bool,
    is_nested: bool,
    parent_aliases: dict[str, str],
) -> None:
    qname, sym_key = qual_key(acc.env.module_name, *prefix_parts, fn.name)
    kind_tag, ep_kind, ep_detail, meta = fn_metadata_and_kind(
        fn, parent_aliases, is_method=is_method
    )
    if ep_kind == "fixture":
        acc.fixtures[ep_detail or fn.name] = sym_key
    is_exp = (not is_nested) and (not fn.name.startswith("_"))
    if not is_nested and not is_method and not fn.name.startswith("_"):
        acc.exported_auto.add(fn.name)
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.env.file_path,
            symbol_key=sym_key,
            kind_id=int(NodeKind[kind_tag]),
            language_id=int(LanguageKind.PYTHON),
            name=fn.name,
            qualified_name=qname,
            signature=format_fn_sig(fn),
            start_line=fn.lineno,
            end_line=fn.end_lineno or fn.lineno,
            is_exported=is_exp,
            metadata=meta,
            cognitive_complexity=compute_cognitive_complexity(fn),
            param_count=count_params(fn),
        )
    )
    _emit_contains(acc, parent_key, sym_key, fn.lineno)
    if ep_kind in ("test", "fixture"):
        acc.edges.extend(
            collect_fixture_param_edges(fn, file_path=acc.env.file_path, sym_key=sym_key)
        )
    local_aliases = dict(parent_aliases)
    _collect_fn_body_imports(fn, acc=acc, sym_key=sym_key, local_aliases=local_aliases)
    ann_nodes: list[ast.expr | None] = [
        fn.returns,
        *(a.annotation for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)),
        fn.args.vararg.annotation if fn.args.vararg else None,
        fn.args.kwarg.annotation if fn.args.kwarg else None,
    ]
    emit_type_refs(ann_nodes, acc=acc, source_key=sym_key, aliases=local_aliases)
    enclosing_cls = (
        qual_key(acc.env.module_name, *prefix_parts)[0] if (is_method and prefix_parts) else ""
    )
    acc.edges.extend(
        extract_function_body_edges(
            fn,
            source_key=sym_key,
            env=acc.env,
            local_aliases=local_aliases,
            enclosing_class=enclosing_cls,
        )
    )
    _extract_nested_defs(
        fn.body,
        acc=acc,
        parent_key=sym_key,
        prefix_parts=(*prefix_parts, fn.name),
        local_aliases=local_aliases,
    )


def _extract_nested_defs(
    stmts: list[ast.stmt],
    *,
    acc: PyModuleAcc,
    parent_key: str,
    prefix_parts: tuple[str, ...],
    local_aliases: dict[str, str],
) -> None:
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            extract_fn_and_nested(
                stmt,
                acc=acc,
                parent_key=parent_key,
                prefix_parts=prefix_parts,
                is_method=False,
                is_nested=True,
                parent_aliases=local_aliases,
            )
        elif nested := child_statement_blocks(stmt):
            _extract_nested_defs(
                nested,
                acc=acc,
                parent_key=parent_key,
                prefix_parts=prefix_parts,
                local_aliases=local_aliases,
            )


def _emit_var_symbol(
    name: str,
    stmt: ast.Assign | ast.AnnAssign,
    *,
    qname: str,
    sym_key: str,
    parent_key: str,
    acc: PyModuleAcc,
) -> None:
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.env.file_path,
            symbol_key=sym_key,
            kind_id=int(NodeKind.VARIABLE),
            language_id=int(LanguageKind.PYTHON),
            name=name,
            qualified_name=qname,
            signature=ast.unparse(stmt),
            start_line=stmt.lineno,
            end_line=stmt.end_lineno or stmt.lineno,
            is_exported=not name.startswith("_"),
        )
    )
    _emit_contains(acc, parent_key, sym_key, stmt.lineno)


def _add_class_attr(
    name: str,
    stmt: ast.Assign | ast.AnnAssign,
    *,
    cls_qname: str,
    cls_key: str,
    acc: PyModuleAcc,
    existing_keys: set[str],
) -> None:
    aq = f"{cls_qname}.{name}"
    ak = f"py:{aq}"
    if ak not in existing_keys:
        existing_keys.add(ak)
        _emit_var_symbol(name, stmt, qname=aq, sym_key=ak, parent_key=cls_key, acc=acc)


def _extract_class_body_items(
    stmt: ast.ClassDef,
    *,
    cls_qname: str,
    cls_key: str,
    acc: PyModuleAcc,
    aliases: dict[str, str],
) -> None:
    existing_keys = {s.symbol_key for s in acc.symbols}
    for item in stmt.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            extract_fn_and_nested(
                item,
                acc=acc,
                parent_key=cls_key,
                prefix_parts=(stmt.name,),
                is_method=True,
                is_nested=False,
                parent_aliases=aliases,
            )
            continue
        attr_pair: tuple[str, ast.AnnAssign | ast.Assign] | None = None
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            attr_pair = (item.target.id, item)
        elif (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
        ):
            attr_pair = (item.targets[0].id, item)
        if attr_pair is not None:
            _add_class_attr(
                attr_pair[0],
                attr_pair[1],
                cls_qname=cls_qname,
                cls_key=cls_key,
                acc=acc,
                existing_keys=existing_keys,
            )


def _collect_class_bases(
    stmt: ast.ClassDef,
    *,
    cls_key: str,
    acc: PyModuleAcc,
    aliases: dict[str, str],
) -> tuple[str, ...]:
    resolved_bases: list[str] = []
    for base in stmt.bases:
        if (bd := _attr_dotted(base)) is None:
            continue
        rb = (
            acc.env.local_symbols[bd].removeprefix("py:")
            if (bd in acc.env.local_symbols and "." not in bd)
            else _resolve_dotted(bd, aliases)
        )
        resolved_bases.append(rb)
        acc.edges.append(
            ExtractedEdge(
                file_path=acc.env.file_path,
                source_key=cls_key,
                target_key=f"py:{rb}",
                kind_id=int(EdgeKind.EXTENDS),
                line=stmt.lineno,
            )
        )
    return tuple(resolved_bases)


def extract_class_def(
    stmt: ast.ClassDef,
    *,
    acc: PyModuleAcc,
    aliases: dict[str, str],
) -> None:
    cls_qname, cls_key = qual_key(acc.env.module_name, stmt.name)
    acc.class_bases[cls_qname] = _collect_class_bases(
        stmt, cls_key=cls_key, acc=acc, aliases=aliases
    )
    is_tbl, is_abs, meta = extract_table_class_orm(
        stmt,
        cls_qname=cls_qname,
        cls_key=cls_key,
        env=acc.env,
        symbols=acc.symbols,
        edges=acc.edges,
    )
    _record_class_table_state(
        stmt, cls_qname=cls_qname, cls_key=cls_key, is_tbl=is_tbl, is_abs=is_abs, meta=meta, acc=acc
    )
    if not stmt.name.startswith("_"):
        acc.exported_auto.add(stmt.name)
    acc.symbols.append(
        ExtractedSymbol(
            file_path=acc.env.file_path,
            symbol_key=cls_key,
            kind_id=int(NodeKind.PG_TABLE if is_tbl else NodeKind.CLASS),
            language_id=int(LanguageKind.PYTHON),
            name=stmt.name,
            qualified_name=cls_qname,
            signature=format_class_sig(stmt),
            start_line=stmt.lineno,
            end_line=stmt.end_lineno or stmt.lineno,
            is_exported=not stmt.name.startswith("_"),
            metadata=tuple(meta),
        )
    )
    _emit_contains(acc, acc.file_key, cls_key, stmt.lineno)
    _extract_class_body_items(stmt, cls_qname=cls_qname, cls_key=cls_key, acc=acc, aliases=aliases)


def _record_class_table_state(
    stmt: ast.ClassDef,
    *,
    cls_qname: str,
    cls_key: str,
    is_tbl: bool,
    is_abs: bool,
    meta: list[tuple[str, str | int | bool]],
    acc: PyModuleAcc,
) -> None:
    meta_dict = dict(meta)
    if (sname_raw := meta_dict.get("schema_name")) is not None:
        sname = str(sname_raw)
        acc.base_schemas[stmt.name] = sname
        acc.base_schemas[cls_qname] = sname
        acc.class_schema_override[cls_qname] = sname
    if is_tbl:
        acc.env.local_tables.add(stmt.name)
        acc.env.table_bases.update((stmt.name, cls_qname))
    elif is_abs:
        acc.env.table_bases.update((stmt.name, cls_qname))
        acc.class_is_abstract.add(cls_qname)
    elif stmt.bases:
        if any(
            kw.arg == "abstract"
            and not (isinstance(kw.value, ast.Constant) and kw.value.value in (False, None, 0))
            for kw in stmt.keywords
        ):
            acc.class_is_abstract.add(cls_qname)
        extract_candidate_columns(
            stmt,
            cls_qname=cls_qname,
            cls_key=cls_key,
            env=acc.env,
            symbols=acc.symbols,
            edges=acc.edges,
        )


def emit_module_var(
    name: str,
    stmt: ast.Assign | ast.AnnAssign,
    value: ast.expr | None,
    *,
    acc: PyModuleAcc,
) -> None:
    qname, sk = qual_key(acc.env.module_name, name)
    if not name.startswith("_"):
        acc.exported_auto.add(name)
    _emit_var_symbol(name, stmt, qname=qname, sym_key=sk, parent_key=acc.file_key, acc=acc)
    extract_registry_assign(name, value, env=acc.env, edges=acc.edges)
    walk_migration_op_calls(
        value,
        file_path=acc.env.file_path,
        source_key=sk,
        str_consts=acc.env.str_consts,
        edges=acc.edges,
    )


__all__ = [
    "ImportCtx",
    "PyModuleAcc",
    "emit_module_var",
    "emit_type_refs",
    "extract_class_def",
    "extract_fn_and_nested",
    "format_class_sig",
    "format_fn_sig",
    "process_dynamic_import_stmt",
    "process_import_stmt",
]
