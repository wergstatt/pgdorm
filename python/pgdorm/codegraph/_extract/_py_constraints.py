"""ORM table constraint, `pgd.Registry(...)`, and `MigrationOp` AST extractors."""

import ast
from collections.abc import Callable, Mapping
from dataclasses import replace

from pgdorm.codegraph._extract._py_semantics import _attr_dotted
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
    RepoState,
    camel_to_snake,
)

_CONSTRAINT_KINDS: dict[str, str] = {
    "Unique": "unique",
    "Index": "index",
    "Check": "check",
    "Exclude": "exclude",
}
MIGRATION_OP_NAMES: frozenset[str] = frozenset(
    {"CreateTable", "AddColumn", "AlterColumn", "CreateIndex", "RenameColumn"}
)


def _kw_map(call: ast.Call) -> dict[str, ast.expr]:
    return {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}


def _resolve_str(expr: ast.expr | None, str_consts: Mapping[str, str]) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name) and expr.id in str_consts:
        return str_consts[expr.id]
    return None


def _emit_constraint_col_refs(
    node: ast.Call,
    *,
    ckey: str,
    cls_key: str,
    file_path: str,
    edges: list[ExtractedEdge],
) -> None:
    seen_cols: set[str] = set()
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id == "cls"
            and not sub.attr.startswith("_")
            and sub.attr not in seen_cols
        ):
            seen_cols.add(sub.attr)
            edges.append(
                ExtractedEdge(
                    file_path=file_path,
                    source_key=ckey,
                    target_key=f"{cls_key}.{sub.attr}",
                    kind_id=int(EdgeKind.REFERENCES),
                    provenance_id=int(ProvenanceKind.ORM_CONTRACT),
                    line=sub.lineno,
                )
            )


def _emit_table_constraint(
    *,
    file_path: str,
    str_consts: Mapping[str, str],
    cls_qname: str,
    cls_key: str,
    node: ast.Call,
    ckind: str,
    symbols: list[ExtractedSymbol],
    edges: list[ExtractedEdge],
) -> None:
    sym_name = _resolve_str(_kw_map(node).get("name"), str_consts) or f"{ckind}_{node.lineno}"
    qname = f"{cls_qname}.{sym_name}"
    ckey = f"py:{qname}"
    symbols.append(
        ExtractedSymbol(
            file_path=file_path,
            symbol_key=ckey,
            kind_id=int(NodeKind.PG_CONSTRAINT),
            language_id=int(LanguageKind.PYTHON),
            name=sym_name,
            qualified_name=qname,
            signature=ast.unparse(node),
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            is_exported=True,
            metadata=(("constraint_kind", ckind),),
        )
    )
    edges.append(
        ExtractedEdge(
            file_path=file_path,
            source_key=cls_key,
            target_key=ckey,
            kind_id=int(EdgeKind.CONTAINS),
            line=node.lineno,
        )
    )
    _emit_constraint_col_refs(node, ckey=ckey, cls_key=cls_key, file_path=file_path, edges=edges)


def extract_constraints(
    fn: ast.FunctionDef,
    *,
    file_path: str,
    str_consts: Mapping[str, str],
    cls_qname: str,
    cls_key: str,
    symbols: list[ExtractedSymbol],
    edges: list[ExtractedEdge],
) -> None:
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            dotted = _attr_dotted(node.func)
            ckind = _CONSTRAINT_KINDS.get(dotted.rsplit(".", maxsplit=1)[-1]) if dotted else None
            if ckind is not None:
                _emit_table_constraint(
                    file_path=file_path,
                    str_consts=str_consts,
                    cls_qname=cls_qname,
                    cls_key=cls_key,
                    node=node,
                    ckind=ckind,
                    symbols=symbols,
                    edges=edges,
                )


def emit_registry_edges(
    value: ast.expr | None,
    *,
    file_path: str,
    reg_key: str,
    resolve_ref: Callable[[ast.expr], str | None],
    edges: list[ExtractedEdge],
) -> None:
    if not isinstance(value, ast.Call):
        return
    dotted = _attr_dotted(value.func)
    if dotted is None or dotted.rsplit(".", maxsplit=1)[-1] != "Registry":
        return
    for arg in value.args:
        if (tkey := resolve_ref(arg)) is not None:
            edges.append(
                ExtractedEdge(
                    file_path=file_path,
                    source_key=tkey,
                    target_key=reg_key,
                    kind_id=int(EdgeKind.REGISTERS_IN),
                    provenance_id=int(ProvenanceKind.ORM_CONTRACT),
                    line=value.lineno,
                )
            )


def _split_schema_table(raw: str, explicit_schema: str | None) -> tuple[str, str]:
    cleaned = raw.strip().strip('"')
    if "." in cleaned:
        sch, tbl = cleaned.split(".", maxsplit=1)
        return sch.strip().strip('"').lower(), tbl.strip().strip('"').lower()
    return (explicit_schema or "").strip().lower(), cleaned.lower()


def _extract_col_names_from_seq(expr: ast.expr | None, str_consts: Mapping[str, str]) -> list[str]:
    if not isinstance(expr, (ast.Tuple, ast.List)):
        return []
    out: list[str] = []
    for elt in expr.elts:
        if (s := _resolve_str(elt, str_consts)) is not None:
            out.append(s)
        elif isinstance(elt, ast.Call):
            ckws = _kw_map(elt)
            cname = _resolve_str(ckws.get("name"), str_consts) or (
                _resolve_str(elt.args[0], str_consts) if elt.args else None
            )
            if cname:
                out.append(cname)
    return out


def _resolve_snapshot_name(expr: ast.expr | None, str_consts: Mapping[str, str]) -> str | None:
    if isinstance(expr, ast.Call):
        kws = _kw_map(expr)
        return _resolve_str(kws.get("name"), str_consts) or (
            _resolve_str(expr.args[0], str_consts) if expr.args else None
        )
    return _resolve_str(expr, str_consts)


def _extract_add_col(
    call: ast.Call, kws: Mapping[str, ast.expr], str_consts: Mapping[str, str]
) -> list[str]:
    col_expr = kws.get("column") or (call.args[1] if len(call.args) >= 2 else None)
    cname = _resolve_snapshot_name(col_expr, str_consts)
    return [cname] if cname else []


def _extract_alter_col(
    call: ast.Call, kws: Mapping[str, ast.expr], str_consts: Mapping[str, str]
) -> list[str]:
    col_expr = (
        kws.get("column")
        or kws.get("column_name")
        or (call.args[1] if len(call.args) >= 2 else None)
    )
    cname = _resolve_str(col_expr, str_consts)
    return [cname] if cname else []


def _extract_index_cols(
    call: ast.Call, kws: Mapping[str, ast.expr], str_consts: Mapping[str, str]
) -> list[str]:
    idx_expr = kws.get("index") or (call.args[1] if len(call.args) >= 2 else None)
    cols_expr = _kw_map(idx_expr).get("columns") if isinstance(idx_expr, ast.Call) else None
    return _extract_col_names_from_seq(cols_expr or kws.get("columns"), str_consts)


def _extract_rename_cols(
    _call: ast.Call, kws: Mapping[str, ast.expr], str_consts: Mapping[str, str]
) -> list[str]:
    return [
        cname
        for key in ("old_name", "new_name")
        if (cname := _resolve_str(kws.get(key), str_consts)) is not None
    ]


_MIG_COL_EXTRACTORS: dict[
    str, Callable[[ast.Call, Mapping[str, ast.expr], Mapping[str, str]], list[str]]
] = {
    "AddColumn": _extract_add_col,
    "AlterColumn": _extract_alter_col,
    "CreateIndex": _extract_index_cols,
    "RenameColumn": _extract_rename_cols,
}


def _extract_mig_cols(
    call: ast.Call,
    op_name: str,
    kws: Mapping[str, ast.expr],
    str_consts: Mapping[str, str],
) -> list[str]:
    fn = _MIG_COL_EXTRACTORS.get(op_name)
    return fn(call, kws, str_consts) if fn is not None else []


def _extract_mig_table_and_cols(
    call: ast.Call,
    op_name: str,
    str_consts: Mapping[str, str],
) -> tuple[str, str, list[str]]:
    kws = _kw_map(call)
    schema_kw = _resolve_str(kws.get("schema"), str_consts)
    tbl_expr = kws.get("table") or (call.args[0] if call.args else None)
    cols: list[str] = []
    if op_name == "CreateTable" and isinstance(tbl_expr, ast.Call):
        tkws = _kw_map(tbl_expr)
        raw_tbl = _resolve_snapshot_name(tbl_expr, str_consts)
        sch = _resolve_str(tkws.get("schema"), str_consts) or schema_kw
        cols.extend(_extract_col_names_from_seq(tkws.get("columns"), str_consts))
    else:
        raw_tbl = _resolve_str(tbl_expr, str_consts)
        sch = schema_kw
    if not raw_tbl:
        return "", "", []
    schema_name, table_name = _split_schema_table(raw_tbl, sch)
    cols.extend(_extract_mig_cols(call, op_name, kws, str_consts))
    return schema_name, table_name, list(dict.fromkeys(c.lower() for c in cols if c))


def emit_migration_op_edges(
    call: ast.Call,
    op_name: str,
    *,
    file_path: str,
    source_key: str,
    str_consts: Mapping[str, str],
    edges: list[ExtractedEdge],
) -> None:
    if op_name not in MIGRATION_OP_NAMES:
        return
    schema_name, table_name, cols = _extract_mig_table_and_cols(call, op_name, str_consts)
    if not table_name:
        return
    tbl_ref = f"{schema_name}.{table_name}" if schema_name else table_name
    edges.append(
        ExtractedEdge(
            file_path=file_path,
            source_key=source_key,
            target_key=f"pg_table:{tbl_ref}",
            kind_id=int(EdgeKind.WRITES_TABLE),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=call.lineno,
            detail="migration_op",
        )
    )
    for col_name in cols:
        edges.append(
            ExtractedEdge(
                file_path=file_path,
                source_key=source_key,
                target_key=f"pg_col:{tbl_ref}.{col_name}",
                kind_id=int(EdgeKind.WRITES_COLUMN),
                provenance_id=int(ProvenanceKind.ORM_CONTRACT),
                line=call.lineno,
                detail="migration_op",
            )
        )


def walk_migration_op_calls(
    expr: ast.expr | None,
    *,
    file_path: str,
    source_key: str,
    str_consts: Mapping[str, str],
    edges: list[ExtractedEdge],
) -> None:
    if expr is None:
        return
    for node in ast.walk(expr):
        if isinstance(node, ast.Call) and (dotted := _attr_dotted(node.func)) is not None:
            op_name = dotted.rsplit(".", maxsplit=1)[-1]
            if op_name in MIGRATION_OP_NAMES:
                emit_migration_op_edges(
                    node,
                    op_name,
                    file_path=file_path,
                    source_key=source_key,
                    str_consts=str_consts,
                    edges=edges,
                )


def record_sql_table(
    table_map: dict[tuple[str, str], str], name: str, schema_name: str, symbol_key: str
) -> None:
    snake = camel_to_snake(name)
    if schema_name:
        table_map[(schema_name.lower(), snake)] = symbol_key
    table_map.setdefault(("", snake), symbol_key)


def _match_table_bases(
    cls_q: str,
    bases: tuple[str, ...],
    st: RepoState,
    resolve_for_file: Callable[[str, str, RepoState], str],
) -> tuple[bool, str]:
    cls_fp = st.class_files.get(cls_q, "")
    matched, inherited = False, ""
    for raw_b in bases:
        resolved_b = resolve_for_file(raw_b, cls_fp, st).removeprefix("py:")
        if resolved_b in st.abstract_tables or resolved_b in st.concrete_tables:
            matched = True
            cand = st.abstract_tables.get(resolved_b) or st.concrete_tables.get(resolved_b, "")
            if cand and not inherited:
                inherited = cand
    return matched, inherited


def _promote_symbol(sym: ExtractedSymbol, st: RepoState) -> ExtractedSymbol:
    if sym.language_id != int(LanguageKind.PYTHON) or sym.kind_id != int(NodeKind.CLASS):
        return sym
    meta = dict(sym.metadata)
    if sym.qualified_name in st.concrete_tables:
        schema = st.concrete_tables[sym.qualified_name]
        if schema and "schema_name" not in meta:
            meta.update(schema_name=schema)
        record_sql_table(st.pg_table_by_sql_name, sym.name, schema, sym.symbol_key)
        return replace(sym, kind_id=int(NodeKind.PG_TABLE), metadata=tuple(meta.items()))
    if sym.qualified_name in st.abstract_tables:
        schema = st.abstract_tables[sym.qualified_name]
        meta.update(is_abstract_table=True)
        if schema and "schema_name" not in meta:
            meta.update(schema_name=schema)
        return replace(sym, metadata=tuple(meta.items()))
    return sym


def promote_cross_file_table_symbols(
    symbols: list[ExtractedSymbol],
    st: RepoState,
    resolve_for_file: Callable[[str, str, RepoState], str],
) -> list[ExtractedSymbol]:
    changed = True
    while changed:
        changed = False
        for cls_q, bases in st.class_bases.items():
            matched, inherited = _match_table_bases(cls_q, bases, st, resolve_for_file)
            if not matched:
                continue
            schema = st.class_schema_override.get(cls_q) or inherited
            target_map = st.abstract_tables if cls_q in st.class_is_abstract else st.concrete_tables
            if cls_q not in target_map or (schema and not target_map[cls_q]):
                target_map[cls_q] = schema
                changed = True
    return [_promote_symbol(sym, st) for sym in symbols]
