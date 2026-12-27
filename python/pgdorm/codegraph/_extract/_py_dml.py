"""ORM query, DML, writable-CTE, context, and executor call analysis helpers."""

import ast
from collections.abc import Mapping
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._py_constraints import emit_migration_op_edges
from pgdorm.codegraph._extract._py_orm import PyExtractEnv, resolve_str_expr
from pgdorm.codegraph._extract._py_semantics import _attr_dotted, _resolve_dotted
from pgdorm.codegraph._extract._types import EdgeKind, ExtractedEdge, ProvenanceKind

_NON_COL_KWARGS: frozenset[str] = frozenset(
    {
        "by",
        "by_name",
        "index_elements",
        "where",
        "constraint",
        "on_conflict",
        "returning",
        "alias",
        "through",
        "reason",
        "on_delete",
        "on_update",
        "options",
        "timeout",
        "isolation",
        "read_only",
        "conflict_target",
    }
)
PGD_READ_FUNCS: frozenset[str] = frozenset({"select", "select_expr"})
PGD_WRITE_FUNCS: frozenset[str] = frozenset({"insert", "insert_many", "update", "delete", "merge"})
_QUERY_JOIN_METHODS: frozenset[str] = frozenset(
    {"join", "left_join", "right_join", "full_join", "from_", "include"}
)
_EXEC_READ_METHODS: frozenset[str] = frozenset({"get", "exists"})
_EXEC_WRITE_METHODS: frozenset[str] = frozenset(
    {"insert", "insert_many", "update", "delete", "stage", "copy_in"}
)
_COL_WRITE_METHODS: frozenset[str] = frozenset({"values", "set", "on_conflict_do_update", "patch"})
_HATCH_NAMES: frozenset[str] = frozenset(
    {"allow_seq_scan", "allow_unprobeable", "run_external_sql_tx"}
)
_NON_TABLE_TYPES: frozenset[str] = frozenset(
    {
        "int",
        "str",
        "float",
        "bool",
        "bytes",
        "list",
        "dict",
        "set",
        "tuple",
        "object",
        "None",
        "Any",
        "Self",
        "Path",
        "Pool",
        "Transaction",
        "Pipeline",
        "FastAPI",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BodyState:
    source_key: str
    is_async: bool
    env: PyExtractEnv
    aliases: dict[str, str]
    enclosing_class: str = ""
    var_tables: dict[str, str] = field(default_factory=dict)
    var_types: dict[str, str] = field(default_factory=dict)
    cte_exprs: dict[str, ast.expr] = field(default_factory=dict)
    cte_writes: dict[int, str] = field(default_factory=dict)
    ctx_stack: list[str] = field(default_factory=list)
    emitted_ctxs: set[str] = field(default_factory=set)
    edges: list[ExtractedEdge] = field(default_factory=list)
    in_tx_param: bool = False
    in_pipe_param: bool = False


def is_probable_table_name(name: str, env: PyExtractEnv, aliases: Mapping[str, str]) -> bool:
    if not name or not name[0].isupper() or name in _NON_TABLE_TYPES:
        return False
    if name in env.local_tables:
        return True
    if name in env.local_classes or (name.isupper() and len(name) > 1):
        return False
    return name in aliases


def resolve_name_key(name: str, st: BodyState) -> str:
    if name in st.env.local_symbols:
        return st.env.local_symbols[name]
    return f"py:{_resolve_dotted(name, st.aliases)}"


def _table_from_call(expr: ast.Call, st: BodyState) -> str | None:
    if isinstance(expr.func, ast.Name):
        if expr.func.id == "aliased" and expr.args:
            return resolve_table_expr(expr.args[0], st)[0]
        if is_probable_table_name(expr.func.id, st.env, st.aliases):
            return resolve_name_key(expr.func.id, st)
    if isinstance(expr.func, ast.Attribute):
        if expr.func.attr == "aliased" and expr.args:
            return resolve_table_expr(expr.args[0], st)[0]
        if (
            expr.func.attr == "patch"
            and isinstance(expr.func.value, ast.Name)
            and is_probable_table_name(expr.func.value.id, st.env, st.aliases)
        ):
            return resolve_name_key(expr.func.value.id, st)
    return None


def _table_from_name(name: str, st: BodyState) -> str | None:
    if name in st.var_tables:
        return st.var_tables[name]
    if name in st.env.table_aliases:
        return st.env.table_aliases[name]
    if is_probable_table_name(name, st.env, st.aliases):
        return resolve_name_key(name, st)
    return None


def resolve_table_expr(expr: ast.expr, st: BodyState) -> tuple[str | None, str | None]:
    if isinstance(expr, ast.Name):
        return _table_from_name(expr.id, st), None
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        tbl = expr.value.id
        if not expr.attr.startswith("_") and (tkey := _table_from_name(tbl, st)) is not None:
            return tkey, expr.attr
        return None, None
    if isinstance(expr, ast.Call):
        return _table_from_call(expr, st), None
    return None, None


def emit_context(st: BodyState, ctx_name: str, line: int) -> None:
    if ctx_name in st.emitted_ctxs:
        return
    st.emitted_ctxs.add(ctx_name)
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=f"ctx:{ctx_name}",
            kind_id=int(EdgeKind.WITHIN_CONTEXT),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=line,
            detail=ctx_name,
        )
    )


def _current_write_detail(st: BodyState, call_node: ast.Call, *, is_builder: bool) -> str:
    if id(call_node) in st.cte_writes:
        return st.cte_writes[id(call_node)]
    if "transaction" in st.ctx_stack or st.in_tx_param:
        return "transaction"
    if "pipeline" in st.ctx_stack or st.in_pipe_param:
        return "pipeline"
    return "builder" if (is_builder and not st.is_async) else ""


def record_table_read(st: BodyState, table_key: str, line: int) -> None:
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=table_key,
            kind_id=int(EdgeKind.READS_TABLE),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=line,
        )
    )


def record_table_write(
    st: BodyState, table_key: str, call_node: ast.Call, *, is_builder: bool
) -> None:
    detail = _current_write_detail(st, call_node, is_builder=is_builder)
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=table_key,
            kind_id=int(EdgeKind.WRITES_TABLE),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=call_node.lineno,
            detail=detail,
        )
    )


def record_col_write(st: BodyState, table_key: str, col_name: str, line: int) -> None:
    if col_name.startswith("_") or col_name in _NON_COL_KWARGS:
        return
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=f"{table_key}.{col_name}",
            kind_id=int(EdgeKind.WRITES_COLUMN),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=line,
        )
    )


def record_col_read(st: BodyState, table_key: str, col_name: str, line: int) -> None:
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=f"{table_key}.{col_name}",
            kind_id=int(EdgeKind.READS_COLUMN),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=line,
        )
    )


def _root_dml_table(expr: ast.expr, st: BodyState) -> str | None:
    cur: ast.expr = expr
    while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
        if cur.func.attr in PGD_WRITE_FUNCS and cur.args:
            return resolve_table_expr(cur.args[0], st)[0]
        cur = cur.func.value
    if (
        isinstance(cur, ast.Call)
        and isinstance(cur.func, ast.Name)
        and cur.func.id in PGD_WRITE_FUNCS
        and cur.args
    ):
        return resolve_table_expr(cur.args[0], st)[0]
    return None


def emit_hatch_if_any(call: ast.Call, last: str, st: BodyState) -> None:
    if last not in _HATCH_NAMES:
        return
    reason = ""
    for kw in call.keywords:
        if kw.arg == "reason":
            reason = resolve_str_expr(kw.value, st.env.str_consts) or ""
    if not reason and call.args:
        reason = resolve_str_expr(call.args[0], st.env.str_consts) or ""
    st.edges.append(
        ExtractedEdge(
            file_path=st.env.file_path,
            source_key=st.source_key,
            target_key=f"hatch:{last}",
            kind_id=int(EdgeKind.USES_ESCAPE_HATCH),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=call.lineno,
            detail=reason,
        )
    )


def _is_pgd_receiver(expr: ast.expr, aliases: Mapping[str, str]) -> bool:
    d = _attr_dotted(expr)
    if d is None:
        return False
    res = _resolve_dotted(d, aliases)
    return res == "pgdorm" or res.startswith("pgdorm.")


def _handle_exec_insert_many(call: ast.Call, st: BodyState) -> None:
    if not call.args:
        return
    tkey, _ = resolve_table_expr(call.args[0], st)
    if tkey is not None:
        record_table_write(st, tkey, call, is_builder=False)
        return
    if isinstance(call.args[0], (ast.List, ast.Tuple)):
        for elt in call.args[0].elts:
            ekey, _ = resolve_table_expr(elt, st)
            if ekey is not None:
                record_table_write(st, ekey, call, is_builder=False)
                return


def _handle_exec_copy_in(call: ast.Call, st: BodyState) -> None:
    tbl_expr: ast.expr | None = call.args[0] if call.args else None
    if tbl_expr is None:
        for kw in call.keywords:
            if kw.arg == "table":
                tbl_expr = kw.value
                break
    if tbl_expr is not None and (tkey := resolve_table_expr(tbl_expr, st)[0]) is not None:
        record_table_write(st, tkey, call, is_builder=False)


def _handle_exec_update(call: ast.Call, st: BodyState) -> None:
    tkey: str | None = None
    for arg in call.args:
        if (cand := resolve_table_expr(arg, st)[0]) is not None:
            tkey = cand
            break
    for kw in call.keywords:
        if kw.arg == "by":
            bt, bc = resolve_table_expr(kw.value, st)
            if bt is not None and bc is not None:
                record_col_read(st, bt, bc, call.lineno)
                tkey = tkey or bt
    if tkey is not None:
        record_table_write(st, tkey, call, is_builder=False)


def _handle_executor_write(call: ast.Call, method: str, st: BodyState) -> None:
    if method == "insert" and len(call.args) == 1:
        if (tkey := resolve_table_expr(call.args[0], st)[0]) is not None:
            record_table_write(st, tkey, call, is_builder=False)
    elif method in ("insert_many", "stage"):
        _handle_exec_insert_many(call, st)
    elif method == "copy_in":
        _handle_exec_copy_in(call, st)
    elif method == "update":
        _handle_exec_update(call, st)
    elif method == "delete" and call.args:
        tkey, col = resolve_table_expr(call.args[0], st)
        if tkey is not None:
            record_table_write(st, tkey, call, is_builder=False)
            if col is not None:
                record_col_read(st, tkey, col, call.lineno)


def _handle_col_write_call(call: ast.Call, func: ast.Attribute, last: str, st: BodyState) -> None:
    tkey = (
        resolve_table_expr(func.value, st)[0]
        if (last == "patch" and isinstance(func.value, ast.Name))
        else _root_dml_table(func.value, st)
    )
    if tkey is None:
        return
    for kw in call.keywords:
        if kw.arg is not None:
            record_col_write(st, tkey, kw.arg, call.lineno)


def _handle_exec_read_call(call: ast.Call, st: BodyState) -> None:
    if not call.args:
        return
    tkey, col = resolve_table_expr(call.args[0], st)
    if tkey is None:
        return
    record_table_read(st, tkey, call.lineno)
    if col is not None:
        record_col_read(st, tkey, col, call.lineno)


def _handle_attr_orm_call(call: ast.Call, func: ast.Attribute, last: str, st: BodyState) -> None:
    if last in _QUERY_JOIN_METHODS:
        for arg in call.args:
            if (tkey := resolve_table_expr(arg, st)[0]) is not None:
                record_table_read(st, tkey, call.lineno)
        for kw in call.keywords:
            if kw.arg == "through" and (tkey := resolve_table_expr(kw.value, st)[0]) is not None:
                record_table_read(st, tkey, call.lineno)
        return
    if last in _COL_WRITE_METHODS:
        _handle_col_write_call(call, func, last, st)
        return
    if last in _EXEC_READ_METHODS:
        _handle_exec_read_call(call, st)
        return
    if last in _EXEC_WRITE_METHODS:
        _handle_executor_write(call, last, st)


def _handle_pgd_read_call(call: ast.Call, st: BodyState) -> None:
    for arg in call.args:
        tkey, col = resolve_table_expr(arg, st)
        if tkey is not None:
            record_table_read(st, tkey, call.lineno)
            if col is not None:
                record_col_read(st, tkey, col, call.lineno)


def handle_orm_call(call: ast.Call, last: str, st: BodyState) -> None:
    emit_migration_op_edges(
        call,
        last,
        file_path=st.env.file_path,
        source_key=st.source_key,
        str_consts=st.env.str_consts,
        edges=st.edges,
    )
    is_pgd = (isinstance(call.func, ast.Name) and last in (PGD_READ_FUNCS | PGD_WRITE_FUNCS)) or (
        isinstance(call.func, ast.Attribute) and _is_pgd_receiver(call.func.value, st.aliases)
    )
    if is_pgd and last in PGD_READ_FUNCS:
        _handle_pgd_read_call(call, st)
        return
    if is_pgd and last in PGD_WRITE_FUNCS:
        if call.args and (tkey := resolve_table_expr(call.args[0], st)[0]) is not None:
            record_table_write(st, tkey, call, is_builder=True)
        return
    if isinstance(call.func, ast.Attribute):
        _handle_attr_orm_call(call, call.func, last, st)
