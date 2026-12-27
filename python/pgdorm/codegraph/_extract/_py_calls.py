"""Function/method body walker emitting calls, instantiations, references, and ORM edges."""

import ast
from collections.abc import Mapping
from dataclasses import replace

from pgdorm.codegraph._extract._py_dml import (
    BodyState,
    emit_context,
    emit_hatch_if_any,
    handle_orm_call,
    is_probable_table_name,
    record_col_read,
    record_col_write,
    resolve_name_key,
    resolve_table_expr,
)
from pgdorm.codegraph._extract._py_orm import PyExtractEnv
from pgdorm.codegraph._extract._py_semantics import _attr_dotted, _resolve_dotted, unwrap_type_expr
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, ProvenanceKind

_WRAPPER_TYPES: frozenset[str] = frozenset(
    {"Create", "Patch", "list", "Sequence", "Iterable", "tuple"}
)
_BUILTIN_TYPES: frozenset[str] = frozenset(
    {
        "int",
        "str",
        "float",
        "bool",
        "bytes",
        "list",
        "dict",
        "set",
        "frozenset",
        "tuple",
        "object",
        "None",
        "Any",
        "Self",
        "Sequence",
        "Mapping",
        "Iterable",
        "Iterator",
        "Callable",
        "Path",
    }
)
_FLUENT_BUILDERS: dict[str, str] = {
    "select": "pgdorm.query.Select",
    "select_expr": "pgdorm.query.Select",
    "insert": "pgdorm.query.Insert",
    "insert_many": "pgdorm.query.Insert",
    "update": "pgdorm.query.Update",
    "delete": "pgdorm.query.Delete",
    "merge": "pgdorm.query.Merge",
}
_CTX_VAR_TYPES: dict[str, str] = {
    "transaction": "pgdorm.runtime.Transaction",
    "savepoint": "pgdorm.runtime.Transaction",
    "pipeline": "pgdorm.runtime.Pipeline",
    "connect": "pgdorm.runtime.Pool",
}


def _table_from_annotation(ann: ast.expr, st: BodyState) -> str | None:
    if isinstance(ann, ast.Name) and is_probable_table_name(ann.id, st.env, st.aliases):
        return resolve_name_key(ann.id, st)
    if isinstance(ann, ast.Subscript):
        base_d = _attr_dotted(ann.value)
        if base_d and base_d.rsplit(".", maxsplit=1)[-1] in _WRAPPER_TYPES:
            return _table_from_annotation(ann.slice, st)
    return None


def _type_from_annotation(ann: ast.expr, st: BodyState) -> str | None:
    dotted = _attr_dotted(unwrap_type_expr(ann))
    if dotted is None:
        return None
    head = dotted.split(".", maxsplit=1)[0]
    if head in _BUILTIN_TYPES:
        return None
    if head in st.aliases:
        return _resolve_dotted(dotted, st.aliases)
    if dotted in st.env.local_symbols:
        return st.env.local_symbols[dotted].removeprefix("py:")
    return None


def _infer_dotted_call_type(func: ast.expr, dotted: str, st: BodyState) -> str | None:
    last = dotted.rsplit(".", maxsplit=1)[-1]
    if last in _FLUENT_BUILDERS:
        resolved = _resolve_dotted(dotted, st.aliases)
        if resolved == last or resolved.startswith("pgdorm."):
            return _FLUENT_BUILDERS[last]
    if isinstance(func, ast.Name):
        if func.id in st.env.local_classes or (func.id in st.aliases and func.id[0].isupper()):
            return resolve_name_key(func.id, st).removeprefix("py:")
    elif (
        isinstance(func, ast.Attribute)
        and last
        and last[0].isupper()
        and dotted.split(".", maxsplit=1)[0] in st.aliases
    ):
        return _resolve_dotted(dotted, st.aliases)
    return None


def _infer_expr_type(expr: ast.expr | None, st: BodyState) -> str | None:
    if expr is None:
        return None
    if isinstance(expr, ast.Name):
        return st.var_types.get(expr.id)
    if not isinstance(expr, ast.Call):
        return None
    if (dotted := _attr_dotted(expr.func)) is not None and (
        direct := _infer_dotted_call_type(expr.func, dotted, st)
    ) is not None:
        return direct
    if isinstance(expr.func, ast.Attribute):
        recv_type = _infer_expr_type(expr.func.value, st)
        if recv_type in _FLUENT_BUILDERS.values():
            return recv_type
    return None


def _seed_param_bindings(fn: ast.FunctionDef | ast.AsyncFunctionDef, st: BodyState) -> BodyState:
    in_tx = False
    in_pipe = False
    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        ann = arg.annotation
        if ann is None:
            continue
        ann_d = _attr_dotted(ann)
        ann_last = ann_d.rsplit(".", maxsplit=1)[-1] if ann_d else ""
        if ann_last in ("Transaction", "ReadTransaction"):
            in_tx = True
            emit_context(st, "transaction", fn.lineno)
        elif ann_last == "Pipeline":
            in_pipe = True
            emit_context(st, "pipeline", fn.lineno)
        if (tbl_key := _table_from_annotation(ann, st)) is not None:
            st.var_tables[arg.arg] = tbl_key
        if (vtype := _type_from_annotation(ann, st)) is not None:
            st.var_types[arg.arg] = vtype
    return replace(st, in_tx_param=in_tx, in_pipe_param=in_pipe)


def _tag_cte_subtree(expr: ast.expr, cte_tag: str, st: BodyState) -> None:
    for node in ast.walk(expr):
        if isinstance(node, ast.Call):
            st.cte_writes[id(node)] = cte_tag
        elif isinstance(node, ast.Name) and node.id in st.cte_exprs:
            _tag_cte_subtree(st.cte_exprs[node.id], cte_tag, st)


def _is_named_call(expr: ast.expr | None, name: str) -> bool:
    if not isinstance(expr, ast.Call):
        return False
    d = _attr_dotted(expr.func)
    return d is not None and d.rsplit(".", maxsplit=1)[-1] == name


def _pre_scan_node(node: ast.AST, st: BodyState) -> None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        tgt = node.targets[0]
        if isinstance(tgt, ast.Name) and _is_named_call(node.value, "cte"):
            st.cte_exprs[tgt.id] = node.value
    elif (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.value is not None
        and _is_named_call(node.value, "cte")
    ):
        st.cte_exprs[node.target.id] = node.value
    elif isinstance(node, ast.Call) and _is_named_call(node, "with_"):
        cte_tag = f"cte:{node.lineno}"
        for sub in (*node.args, *(kw.value for kw in node.keywords)):
            _tag_cte_subtree(sub, cte_tag, st)
    for child in ast.iter_child_nodes(node):
        _pre_scan_node(child, st)


def _detect_with_context(item: ast.withitem) -> tuple[str | None, str | None]:
    if not isinstance(item.context_expr, ast.Call):
        return None, None
    d = _attr_dotted(item.context_expr.func)
    if d is None:
        return None, None
    last = d.rsplit(".", maxsplit=1)[-1]
    ctx: str | None = None
    if last in ("transaction", "savepoint"):
        ctx = "transaction"
    elif last == "pipeline":
        ctx = "pipeline"
    elif last == "with_rls":
        ctx = "rls"
    return ctx, _CTX_VAR_TYPES.get(last)


def _emit_name_call_edge(call: ast.Call, fname: str, st: BodyState) -> None:
    tkey = resolve_name_key(fname, st)
    is_ctor = is_probable_table_name(fname, st.env, st.aliases) or (fname in st.env.local_classes)
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=tkey,
            kind_id=int(EdgeKind.INSTANTIATES if is_ctor else EdgeKind.CALLS),
            line=call.lineno,
        )
    )
    if is_ctor:
        for kw in call.keywords:
            if kw.arg is not None:
                record_col_write(st, tkey, kw.arg, call.lineno)


def _emit_attr_call_edge(
    call: ast.Call, func: ast.Attribute, dotted: str | None, st: BodyState
) -> None:
    if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls") and st.enclosing_class:
        st.edges.append(
            ExtractedEdge(
                file_path=st.env.file_path,
                source_key=st.source_key,
                target_key=f"py:{st.enclosing_class}.{func.attr}",
                kind_id=int(EdgeKind.CALLS),
                provenance_id=int(ProvenanceKind.AST),
                line=call.lineno,
            )
        )
        return
    if dotted is not None:
        head = dotted.split(".", maxsplit=1)[0]
        if head in st.aliases or head in st.env.local_symbols:
            st.edges.append(
                ExtractedEdge(
                    file_path=st.env.file_path,
                    source_key=st.source_key,
                    target_key=f"py:{_resolve_dotted(dotted, st.aliases)}",
                    kind_id=int(EdgeKind.CALLS),
                    line=call.lineno,
                )
            )
            return
    if (recv_type := _infer_expr_type(func.value, st)) is not None:
        st.edges.append(
            ExtractedEdge(
                file_path=st.env.file_path,
                source_key=st.source_key,
                target_key=f"py:{recv_type}.{func.attr}",
                kind_id=int(EdgeKind.CALLS),
                provenance_id=int(ProvenanceKind.TYPE_RESOLVED),
                line=call.lineno,
            )
        )
        return
    if not func.attr.startswith("__"):
        st.edges.append(
            ExtractedEdge(
                file_path=st.env.file_path,
                source_key=st.source_key,
                target_key=f"py_method:{func.attr}",
                kind_id=int(EdgeKind.CALLS),
                provenance_id=int(ProvenanceKind.HEURISTIC),
                line=call.lineno,
                confidence=60,
            )
        )


def _handle_call(call: ast.Call, st: BodyState) -> None:
    if isinstance(call.func, ast.Name):
        last = call.func.id
        emit_hatch_if_any(call, last, st)
        _emit_name_call_edge(call, call.func.id, st)
    elif isinstance(call.func, ast.Attribute):
        dotted = _attr_dotted(call.func)
        last = call.func.attr
        emit_hatch_if_any(call, last, st)
        _emit_attr_call_edge(call, call.func, dotted, st)
    else:
        return
    handle_orm_call(call, last, st)


def _walk_call_expr(expr: ast.Call, st: BodyState) -> None:
    _handle_call(expr, st)
    for sub in (*expr.args, *(kw.value for kw in expr.keywords)):
        _walk_expr(sub, st)
    if isinstance(expr.func, ast.Attribute):
        if not (isinstance(expr.func.value, ast.Name) and expr.func.value.id in st.aliases):
            _walk_expr(expr.func.value, st)
    elif not isinstance(expr.func, ast.Name):
        _walk_expr(expr.func, st)


def _walk_expr(expr: ast.expr | None, st: BodyState) -> None:
    if expr is None:
        return
    if isinstance(expr, ast.Call):
        _walk_call_expr(expr, st)
        return
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        tkey, col = resolve_table_expr(expr, st)
        if tkey is not None and col is not None:
            record_col_read(st, tkey, col, expr.lineno)
        return
    if isinstance(expr, ast.Name):
        if (
            expr.id in st.aliases
            and expr.id not in st.var_tables
            and not is_probable_table_name(expr.id, st.env, st.aliases)
        ):
            st.edges.append(
                ExtractedEdge(
                    file_path=st.env.file_path,
                    source_key=st.source_key,
                    target_key=f"py:{st.aliases[expr.id]}",
                    kind_id=int(EdgeKind.REFERENCES),
                    line=expr.lineno,
                )
            )
        return
    for child in ast.iter_child_nodes(expr):
        if isinstance(child, ast.expr):
            _walk_expr(child, st)


def _walk_with_stmt(stmt: ast.With | ast.AsyncWith, st: BodyState) -> None:
    pushed = 0
    for item in stmt.items:
        _walk_expr(item.context_expr, st)
        ctx, var_type = _detect_with_context(item)
        if var_type is not None and isinstance(item.optional_vars, ast.Name):
            st.var_types[item.optional_vars.id] = var_type
        if ctx is not None:
            emit_context(st, ctx, stmt.lineno)
            st.ctx_stack.append(ctx)
            pushed += 1
    _walk_stmts(stmt.body, st)
    for _ in range(pushed):
        st.ctx_stack.pop()


def _bind_ann_assign(stmt: ast.AnnAssign, st: BodyState) -> None:
    if not isinstance(stmt.target, ast.Name):
        return
    tname = stmt.target.id
    tkey = _table_from_annotation(stmt.annotation, st) or (
        resolve_table_expr(stmt.value, st)[0] if stmt.value is not None else None
    )
    if tkey is not None:
        st.var_tables[tname] = tkey
    if vtype := _type_from_annotation(stmt.annotation, st) or _infer_expr_type(stmt.value, st):
        st.var_types[tname] = vtype


def _walk_assign_stmt(stmt: ast.Assign | ast.AnnAssign, st: BodyState) -> None:
    if isinstance(stmt, ast.AnnAssign):
        _bind_ann_assign(stmt, st)
        _walk_expr(stmt.value, st)
        return
    if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        tname = stmt.targets[0].id
        if (tkey := resolve_table_expr(stmt.value, st)[0]) is not None:
            st.var_tables[tname] = tkey
        if (vtype := _infer_expr_type(stmt.value, st)) is not None:
            st.var_types[tname] = vtype
    _walk_expr(stmt.value, st)


def _walk_control_stmt(stmt: ast.stmt, st: BodyState) -> bool:
    if isinstance(stmt, ast.If):
        _walk_expr(stmt.test, st)
        _walk_stmts(stmt.body, st)
        _walk_stmts(stmt.orelse, st)
        return True
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        _walk_expr(stmt.iter, st)
        _walk_stmts(stmt.body, st)
        _walk_stmts(stmt.orelse, st)
        return True
    if isinstance(stmt, ast.While):
        _walk_expr(stmt.test, st)
        _walk_stmts(stmt.body, st)
        _walk_stmts(stmt.orelse, st)
        return True
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        _walk_stmts(stmt.body, st)
        for h in stmt.handlers:
            _walk_stmts(h.body, st)
        _walk_stmts(stmt.orelse, st)
        _walk_stmts(stmt.finalbody, st)
        return True
    if isinstance(stmt, ast.Match):
        _walk_expr(stmt.subject, st)
        for case in stmt.cases:
            _walk_expr(case.guard, st)
            _walk_stmts(case.body, st)
        return True
    return False


def _walk_stmts(stmts: list[ast.stmt], st: BodyState) -> None:
    for stmt in stmts:
        if isinstance(
            stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)
        ):
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            _walk_with_stmt(stmt, st)
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            _walk_assign_stmt(stmt, st)
        elif not _walk_control_stmt(stmt, st):
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, ast.expr):
                    _walk_expr(child, st)


def extract_function_body_edges(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    source_key: str,
    env: PyExtractEnv,
    local_aliases: Mapping[str, str],
    enclosing_class: str = "",
) -> list[ExtractedEdge]:
    st = BodyState(
        source_key=source_key,
        is_async=isinstance(fn, ast.AsyncFunctionDef),
        env=env,
        aliases=dict(local_aliases),
        enclosing_class=enclosing_class,
    )
    st = _seed_param_bindings(fn, st)
    for stmt in fn.body:
        _pre_scan_node(stmt, st)
    _walk_stmts(fn.body, st)
    return st.edges
