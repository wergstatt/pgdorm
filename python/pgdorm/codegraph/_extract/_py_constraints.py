"""ORM table constraint (`__constraints__`) and `pgd.Registry(...)` AST extractors."""

import ast
from collections.abc import Callable, Mapping

from pgdorm.codegraph._extract._py_semantics import _attr_dotted
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
)

_CONSTRAINT_KINDS: dict[str, str] = {
    "Unique": "unique",
    "Index": "index",
    "Check": "check",
    "Exclude": "exclude",
}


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
