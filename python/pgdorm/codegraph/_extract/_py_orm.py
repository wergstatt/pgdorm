"""ORM schema, column, constraint, and registry AST extractors."""

import ast
from collections.abc import Mapping
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._py_constraints import emit_registry_edges, extract_constraints
from pgdorm.codegraph._extract._py_semantics import _attr_dotted, _resolve_dotted
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
)

_PY_TO_SQL: dict[str, str] = {
    "int": "bigint",
    "str": "text",
    "bool": "boolean",
    "float": "double precision",
    "UUID": "uuid",
    "datetime": "timestamptz",
    "date": "date",
    "Decimal": "numeric",
    "bytes": "bytea",
    "dict": "jsonb",
}
_STD_TABLE_BASES: frozenset[str] = frozenset(
    {
        "Table",
        "TypeTable",
        "pgdorm.Table",
        "pgdorm.TypeTable",
        "pgdorm.model.Table",
        "pgdorm.model.TypeTable",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PyExtractEnv:
    file_path: str
    module_name: str
    aliases: Mapping[str, str]
    local_symbols: Mapping[str, str]
    local_tables: set[str]
    local_classes: set[str]
    str_consts: Mapping[str, str]
    table_bases: set[str]
    base_schemas: Mapping[str, str]
    table_aliases: Mapping[str, str] = field(default_factory=dict)


def qual_key(module_name: str, *parts: str) -> tuple[str, str]:
    qname = ".".join([module_name, *parts] if module_name else list(parts))
    return qname, f"py:{qname}"


def resolve_str_expr(expr: ast.expr | None, str_consts: Mapping[str, str]) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name) and expr.id in str_consts:
        return str_consts[expr.id]
    return None


def _is_truthy_kw(expr: ast.expr | None) -> bool:
    return expr is not None and not (
        isinstance(expr, ast.Constant) and expr.value in (False, None, 0, "")
    )


def _is_false_kw(expr: ast.expr | None) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is False


def _kw_map(call_or_cls: ast.Call | ast.ClassDef) -> dict[str, ast.expr]:
    return {kw.arg: kw.value for kw in call_or_cls.keywords if kw.arg is not None}


def is_pg_table_base(resolved: str, table_bases: set[str]) -> bool:
    last = resolved.rsplit(".", maxsplit=1)[-1]
    return resolved in _STD_TABLE_BASES or resolved in table_bases or last in table_bases


def _unwrap_subscript(inner: ast.Subscript) -> tuple[ast.expr, bool, bool]:
    sub_d = _attr_dotted(inner.value)
    sub_name = sub_d.rsplit(".", maxsplit=1)[-1] if sub_d else ""
    if sub_name == "Optional":
        return inner.slice, True, True
    if sub_name == "Annotated" and isinstance(inner.slice, ast.Tuple) and inner.slice.elts:
        return inner.slice.elts[0], False, True
    return inner, False, False


def _unwrap_once(inner: ast.expr) -> tuple[ast.expr, bool, bool]:
    if isinstance(inner, ast.Subscript):
        return _unwrap_subscript(inner)
    if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.BitOr):
        left_none = isinstance(inner.left, ast.Constant) and inner.left.value is None
        right_none = isinstance(inner.right, ast.Constant) and inner.right.value is None
        if left_none or right_none:
            return (inner.right if left_none else inner.left), True, True
    return inner, False, False


def _unwrap_col_type(ann: ast.expr) -> tuple[bool, str, bool]:
    if not isinstance(ann, ast.Subscript):
        return False, "", False
    base_d = _attr_dotted(ann.value)
    if base_d is None or base_d.rsplit(".", maxsplit=1)[-1] != "Col":
        return False, "", False
    inner = ann.slice
    nullable = False
    while True:
        inner, became_null, changed = _unwrap_once(inner)
        nullable = nullable or became_null
        if not changed:
            break
    inner_d = _attr_dotted(inner)
    type_name = inner_d.rsplit(".", maxsplit=1)[-1] if inner_d else ""
    return True, _PY_TO_SQL.get(type_name, ""), nullable


def resolve_ref_key(expr: ast.expr, env: PyExtractEnv) -> str | None:
    dotted = _attr_dotted(expr)
    if dotted is None:
        return None
    head, sep, _ = dotted.partition(".")
    if not sep and head in env.local_symbols:
        return env.local_symbols[head]
    return f"py:{_resolve_dotted(dotted, env.aliases)}"


def _inherited_schema(resolved_bases: list[str], env: PyExtractEnv) -> str:
    for rb in resolved_bases:
        hit = env.base_schemas.get(rb) or env.base_schemas.get(rb.rsplit(".", maxsplit=1)[-1])
        if hit:
            return hit
    return ""


def extract_table_class_orm(
    cls: ast.ClassDef,
    *,
    cls_qname: str,
    cls_key: str,
    env: PyExtractEnv,
    symbols: list[ExtractedSymbol],
    edges: list[ExtractedEdge],
) -> tuple[bool, bool, list[tuple[str, str | int | bool]]]:
    kws = _kw_map(cls)
    resolved_bases = [
        _resolve_dotted(d, env.aliases)
        for base in cls.bases
        if (d := _attr_dotted(base)) is not None
    ]
    inherits_table = any(is_pg_table_base(b, env.table_bases) for b in resolved_bases)
    is_abstract = _is_truthy_kw(kws.get("abstract"))
    meta: list[tuple[str, str | int | bool]] = []

    schema_val = resolve_str_expr(kws.get("schema"), env.str_consts)
    if schema_val:
        meta.append(("schema_name", schema_val))
    elif _is_truthy_kw(kws.get("temp")):
        meta.append(("schema_name", "pg_temp"))
    elif inherits_table and (inh := _inherited_schema(resolved_bases, env)):
        meta.append(("schema_name", inh))

    if _is_truthy_kw(kws.get("read_only")):
        meta.append(("is_read_only", True))
        edges.append(
            ExtractedEdge(
                file_path=env.file_path,
                source_key=cls_key,
                target_key="hatch:read_only",
                kind_id=int(EdgeKind.USES_ESCAPE_HATCH),
                provenance_id=int(ProvenanceKind.ORM_CONTRACT),
                line=cls.lineno,
                detail="read_only=True",
            )
        )
    if (doc := resolve_str_expr(kws.get("comment"), env.str_consts)) is not None:
        meta.append(("comment", doc))
    if inherits_table and is_abstract:
        meta.append(("is_abstract_table", True))
        return False, True, meta
    if inherits_table:
        extract_candidate_columns(
            cls, cls_qname=cls_qname, cls_key=cls_key, env=env, symbols=symbols, edges=edges
        )
        return True, False, meta
    return False, False, meta


def extract_candidate_columns(
    cls: ast.ClassDef,
    *,
    cls_qname: str,
    cls_key: str,
    env: PyExtractEnv,
    symbols: list[ExtractedSymbol],
    edges: list[ExtractedEdge],
) -> None:
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            _extract_column_stmt(
                stmt, cls_qname=cls_qname, cls_key=cls_key, env=env, symbols=symbols, edges=edges
            )
        elif isinstance(stmt, ast.FunctionDef) and stmt.name == "__constraints__":
            extract_constraints(
                stmt,
                file_path=env.file_path,
                str_consts=env.str_consts,
                cls_qname=cls_qname,
                cls_key=cls_key,
                symbols=symbols,
                edges=edges,
            )


def _apply_col_builder(
    call: ast.Call,
    *,
    col_key: str,
    cls_key: str,
    sql_type: str,
    env: PyExtractEnv,
    meta: list[tuple[str, str | int | bool]],
    edges: list[ExtractedEdge],
) -> str:
    bd = _attr_dotted(call.func)
    builder = bd.rsplit(".", maxsplit=1)[-1] if bd else ""
    kws = _kw_map(call)
    if builder == "jsonb":
        sql_type = "jsonb"
    if builder == "pk":
        meta.append(("is_pk", True))
    if builder in ("fk", "self_fk", "logical_fk"):
        meta.append(("is_fk", True))
        _emit_fk_edges(
            call, builder=builder, col_key=col_key, cls_key=cls_key, kws=kws, env=env, edges=edges
        )
    if _is_truthy_kw(kws.get("unique")):
        meta.append(("is_unique", True))
    if _is_truthy_kw(kws.get("immutable")):
        _emit_hatch(env, col_key, "hatch:immutable", "immutable=True", call.lineno, edges)
    if builder == "public_id" and _is_false_kw(kws.get("server_managed")):
        _emit_hatch(
            env, col_key, "hatch:server_managed", "server_managed=False", call.lineno, edges
        )
    if (comment := resolve_str_expr(kws.get("comment"), env.str_consts)) is not None:
        meta.append(("comment", comment))
    return sql_type


def _emit_hatch(
    env: PyExtractEnv,
    source_key: str,
    target_key: str,
    detail: str,
    line: int,
    edges: list[ExtractedEdge],
) -> None:
    edges.append(
        ExtractedEdge(
            file_path=env.file_path,
            source_key=source_key,
            target_key=target_key,
            kind_id=int(EdgeKind.USES_ESCAPE_HATCH),
            provenance_id=int(ProvenanceKind.ORM_CONTRACT),
            line=line,
            detail=detail,
        )
    )


def _extract_column_stmt(
    stmt: ast.AnnAssign,
    *,
    cls_qname: str,
    cls_key: str,
    env: PyExtractEnv,
    symbols: list[ExtractedSymbol],
    edges: list[ExtractedEdge],
) -> None:
    assert isinstance(stmt.target, ast.Name)
    is_col, sql_type, is_nullable = _unwrap_col_type(stmt.annotation)
    if not is_col:
        return
    col_name = stmt.target.id
    qname = f"{cls_qname}.{col_name}"
    col_key = f"py:{qname}"
    meta: list[tuple[str, str | int | bool]] = []
    if isinstance(stmt.value, ast.Call):
        sql_type = _apply_col_builder(
            stmt.value,
            col_key=col_key,
            cls_key=cls_key,
            sql_type=sql_type,
            env=env,
            meta=meta,
            edges=edges,
        )
    if sql_type:
        meta.append(("sql_type", sql_type))
    if is_nullable:
        meta.append(("is_nullable", True))
    symbols.append(
        ExtractedSymbol(
            file_path=env.file_path,
            symbol_key=col_key,
            kind_id=int(NodeKind.PG_COLUMN),
            language_id=int(LanguageKind.PYTHON),
            name=col_name,
            qualified_name=qname,
            signature=f"{col_name}: {ast.unparse(stmt.annotation)}",
            start_line=stmt.lineno,
            end_line=stmt.end_lineno or stmt.lineno,
            is_exported=not col_name.startswith("_"),
            metadata=tuple(meta),
        )
    )
    edges.append(
        ExtractedEdge(
            file_path=env.file_path,
            source_key=cls_key,
            target_key=col_key,
            kind_id=int(EdgeKind.CONTAINS),
            line=stmt.lineno,
        )
    )


def _emit_fk_edges(
    call: ast.Call,
    *,
    builder: str,
    col_key: str,
    cls_key: str,
    kws: dict[str, ast.expr],
    env: PyExtractEnv,
    edges: list[ExtractedEdge],
) -> None:
    target_key: str | None = cls_key if builder == "self_fk" else None
    if target_key is None and call.args:
        target_key = resolve_ref_key(call.args[0], env)
    if target_key is not None:
        if builder == "logical_fk":
            detail, confidence = "logical_fk", 85
        else:
            on_del = kws.get("on_delete")
            on_del_d = _attr_dotted(on_del) if on_del is not None else None
            detail = on_del_d.rsplit(".", maxsplit=1)[-1] if on_del_d is not None else ""
            confidence = 100
        edges.append(
            ExtractedEdge(
                file_path=env.file_path,
                source_key=col_key,
                target_key=target_key,
                kind_id=int(EdgeKind.FK_REFERENCES),
                provenance_id=int(ProvenanceKind.ORM_CONTRACT),
                line=call.lineno,
                confidence=confidence,
                detail=detail,
            )
        )
    if builder == "logical_fk":
        reason = resolve_str_expr(kws.get("reason"), env.str_consts) or "logical_fk"
        _emit_hatch(env, col_key, "hatch:logical_fk", reason, call.lineno, edges)


def extract_registry_assign(
    target_name: str,
    value: ast.expr | None,
    *,
    env: PyExtractEnv,
    edges: list[ExtractedEdge],
) -> None:
    _, reg_key = qual_key(env.module_name, target_name)
    emit_registry_edges(
        value,
        file_path=env.file_path,
        reg_key=reg_key,
        resolve_ref=lambda arg: resolve_ref_key(arg, env),
        edges=edges,
    )
