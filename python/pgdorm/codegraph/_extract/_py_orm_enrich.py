"""Pure-stdlib pgdorm ORM schema extractor: tables, columns, FKs, constraints, registries."""

import ast
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
)

__all__ = [
    "OrmTableContext",
    "attr_dotted",
    "extract_pg_column",
    "extract_pg_constraints",
    "extract_pg_table_meta",
    "extract_registry_edges",
    "extract_table_schema",
    "is_pascal_name",
    "is_pgdorm_leaf",
    "kw_str",
    "orm_edge",
    "resolve_dotted",
    "resolve_target",
]

_COL_BUILDERS: frozenset[str] = frozenset(
    {
        "col",
        "pk",
        "fk",
        "self_fk",
        "logical_fk",
        "public_id",
        "jsonb",
        "generated",
        "created_at",
        "updated_at",
        "discriminator",
    }
)
_CONSTRAINT_BUILDERS: frozenset[str] = frozenset({"Unique", "Index", "Check", "Exclude"})

_PY_TO_SQL_TYPE: dict[str, str] = {
    "int": "bigint",
    "str": "text",
    "bool": "boolean",
    "float": "double precision",
    "bytes": "bytea",
    "UUID": "uuid",
    "datetime": "timestamptz",
    "date": "date",
    "time": "time",
    "Decimal": "numeric",
    "TsVector": "tsvector",
    "TsQuery": "tsquery",
    "Int2": "smallint",
    "Int4": "integer",
    "BigInt": "bigint",
}


@dataclass(frozen=True, kw_only=True, slots=True)
class OrmTableContext:
    file_path: str
    cls_key: str
    cls_qname: str
    aliases: dict[str, str]
    local_keys: dict[str, str]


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


def resolve_target(dotted: str, aliases: dict[str, str], local_keys: dict[str, str]) -> str:
    if dotted in local_keys:
        return local_keys[dotted]
    return f"py:{resolve_dotted(dotted, aliases)}"


def is_pascal_name(name: str) -> bool:
    """Return True for PascalCase class identifiers (excluding `ALL_CAPS` constants)."""
    return bool(name) and name[0].isupper() and any(c.islower() for c in name)


def is_pgdorm_leaf(
    dotted: str | None, aliases: dict[str, str], targets: frozenset[str]
) -> str | None:
    if dotted is None:
        return None
    resolved = resolve_dotted(dotted, aliases)
    if "." not in resolved:
        return None
    prefix, leaf = resolved.rsplit(".", maxsplit=1)
    if leaf in targets and (prefix == "pgdorm" or prefix.startswith("pgdorm.")):
        return leaf
    return None


def _kw_value(call: ast.Call, name: str) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _kw_bool(call: ast.Call, name: str) -> bool | None:
    val = _kw_value(call, name)
    if isinstance(val, ast.Constant) and isinstance(val.value, bool):
        return val.value
    return None


def _is_enabled_expr(val: ast.expr | None) -> bool:
    return val is not None and not (isinstance(val, ast.Constant) and val.value in (False, None))


def kw_str(call: ast.Call, name: str) -> str:
    val = _kw_value(call, name)
    if isinstance(val, ast.Constant) and isinstance(val.value, str):
        return val.value
    return ""


def orm_edge(
    file_path: str,
    source_key: str,
    target_key: str,
    kind_id: int,
    line: int,
    *,
    provenance_id: int = ProvenanceKind.ORM_SCHEMA,
    confidence: int = 100,
    detail: str = "",
) -> ExtractedEdge:
    return ExtractedEdge(
        file_path=file_path,
        source_key=source_key,
        target_key=target_key,
        kind_id=kind_id,
        provenance_id=provenance_id,
        line=line,
        confidence=confidence,
        detail=detail,
    )


def extract_table_schema(
    node: ast.ClassDef,
    *,
    str_consts: Mapping[str, str] | None = None,
    inherited_schema: str = "",
) -> str:
    """Resolve explicit, constant-referenced, temp, or inherited schema name for a `pg.Table`."""
    is_temp = False
    for kw in node.keywords:
        if kw.arg == "schema":
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
            if isinstance(kw.value, ast.Name) and str_consts and kw.value.id in str_consts:
                return str_consts[kw.value.id]
        elif kw.arg == "temp" and _is_enabled_expr(kw.value):
            is_temp = True
    return "pg_temp" if is_temp else inherited_schema


def extract_pg_table_meta(
    node: ast.ClassDef,
    *,
    file_path: str,
    cls_key: str,
    str_consts: Mapping[str, str] | None = None,
    inherited_schema: str = "",
) -> tuple[tuple[tuple[str, str | int | bool], ...], list[ExtractedEdge]]:
    """Extract schema/read_only metadata and escape hatches for a `pg.Table` class."""
    meta: list[tuple[str, str | int | bool]] = []
    edges: list[ExtractedEdge] = []
    schema = extract_table_schema(node, str_consts=str_consts, inherited_schema=inherited_schema)
    if schema:
        meta.append(("schema_name", schema))
    for kw in node.keywords:
        if kw.arg == "read_only" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            meta.append(("is_read_only", True))
            edges.append(
                orm_edge(
                    file_path,
                    cls_key,
                    "hatch:read_only",
                    EdgeKind.USES_ESCAPE_HATCH,
                    node.lineno,
                    detail="read_only=True",
                )
            )
    return tuple(meta), edges


def _unwrap_col_annotation(ann: ast.expr) -> tuple[bool, ast.expr]:
    if isinstance(ann, ast.Subscript):
        dotted = attr_dotted(ann.value)
        if dotted is not None and dotted.rsplit(".", maxsplit=1)[-1] == "Col":
            return True, ann.slice
    return False, ann


def _infer_sql_type(inner: ast.expr, builder: str | None) -> tuple[str, bool]:
    if builder == "jsonb":
        return "jsonb", False
    nullable = False
    cur = inner
    if isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.BitOr):
        sides = [cur.left, cur.right]
        non_none = [s for s in sides if not (isinstance(s, ast.Constant) and s.value is None)]
        nullable = len(non_none) < len(sides)
        if non_none:
            cur = non_none[0]
    elif isinstance(cur, ast.Subscript):
        head = attr_dotted(cur.value)
        leaf = head.rsplit(".", maxsplit=1)[-1] if head else ""
        if leaf == "Annotated" and isinstance(cur.slice, ast.Tuple) and cur.slice.elts:
            cur = cur.slice.elts[0]
        elif leaf == "Optional":
            nullable = True
            cur = cur.slice
    raw = ast.unparse(cur)
    leaf_name = raw.rsplit(".", maxsplit=1)[-1]
    return _PY_TO_SQL_TYPE.get(leaf_name, leaf_name), nullable


def _column_builder_leaf(
    value: ast.expr | None, aliases: dict[str, str]
) -> tuple[str | None, ast.Call | None]:
    if not isinstance(value, ast.Call):
        return None, None
    dotted = attr_dotted(value.func)
    leaf = is_pgdorm_leaf(dotted, aliases, _COL_BUILDERS)
    if leaf is None and dotted is not None and dotted in _COL_BUILDERS:
        leaf = dotted
    return leaf, value if leaf is not None else None


def _on_delete_detail(call: ast.Call) -> str:
    val = _kw_value(call, "on_delete")
    return ast.unparse(val) if val is not None else ""


def _column_fk_edges(
    builder: str,
    call: ast.Call,
    col_key: str,
    line: int,
    ctx: OrmTableContext,
) -> tuple[bool, str, list[ExtractedEdge]]:
    if builder == "self_fk":
        edge = orm_edge(
            ctx.file_path,
            col_key,
            ctx.cls_key,
            EdgeKind.FK_REFERENCES,
            line,
            detail=_on_delete_detail(call),
        )
        return True, ctx.cls_key, [edge]
    if builder not in ("fk", "logical_fk") or not call.args:
        return False, "", []
    if (dotted := attr_dotted(call.args[0])) is None:
        return False, "", []
    fk_target = resolve_target(dotted, ctx.aliases, ctx.local_keys)
    is_logical = builder == "logical_fk"
    edges = [
        orm_edge(
            ctx.file_path,
            col_key,
            fk_target,
            EdgeKind.FK_REFERENCES,
            line,
            confidence=85 if is_logical else 100,
            detail="logical_fk" if is_logical else _on_delete_detail(call),
        )
    ]
    if is_logical:
        reason = kw_str(call, "reason") or "logical_fk"
        edges.append(
            orm_edge(
                ctx.file_path, col_key, fk_target, EdgeKind.USES_ESCAPE_HATCH, line, detail=reason
            )
        )
    return True, fk_target, edges


def _column_hatch_edges(
    call: ast.Call, col_key: str, line: int, ctx: OrmTableContext
) -> list[ExtractedEdge]:
    edges: list[ExtractedEdge] = []
    if _kw_bool(call, "immutable") is True:
        edges.append(
            orm_edge(
                ctx.file_path,
                col_key,
                "hatch:immutable",
                EdgeKind.USES_ESCAPE_HATCH,
                line,
                detail="immutable=True",
            )
        )
    if _kw_bool(call, "server_managed") is False:
        edges.append(
            orm_edge(
                ctx.file_path,
                col_key,
                "hatch:server_managed_false",
                EdgeKind.USES_ESCAPE_HATCH,
                line,
                detail="server_managed=False",
            )
        )
    return edges


def _column_fk_and_hatches(
    builder: str | None,
    call: ast.Call | None,
    col_key: str,
    line: int,
    ctx: OrmTableContext,
) -> tuple[bool, str, list[ExtractedEdge]]:
    if call is None or builder is None:
        return False, "", []
    is_fk, fk_target, edges = _column_fk_edges(builder, call, col_key, line, ctx)
    edges.extend(_column_hatch_edges(call, col_key, line, ctx))
    return is_fk, fk_target, edges


def extract_pg_column(
    stmt: ast.AnnAssign,
    *,
    ctx: OrmTableContext,
) -> tuple[ExtractedSymbol, list[ExtractedEdge]] | None:
    """Promote a `Col[T]` attribute inside a `PG_TABLE` to a `PG_COLUMN` symbol."""
    if not isinstance(stmt.target, ast.Name):
        return None
    is_col_ann, inner_ann = _unwrap_col_annotation(stmt.annotation)
    builder, call = _column_builder_leaf(stmt.value, ctx.aliases)
    if not is_col_ann and builder is None:
        return None
    col_name = stmt.target.id
    qname = f"{ctx.cls_qname}.{col_name}"
    col_key = f"py:{qname}"
    sql_type, is_nullable = _infer_sql_type(inner_ann, builder)
    is_pk = builder == "pk"
    is_unique = (
        is_pk
        or builder == "public_id"
        or (call is not None and _is_enabled_expr(_kw_value(call, "unique")))
    )
    is_fk, fk_target, edges = _column_fk_and_hatches(builder, call, col_key, stmt.lineno, ctx)
    meta: list[tuple[str, str | int | bool]] = [("sql_type", sql_type)]
    if is_pk:
        meta.append(("is_pk", True))
    if is_fk:
        meta.append(("is_fk", True))
    if is_unique:
        meta.append(("is_unique", True))
    if is_nullable:
        meta.append(("is_nullable", True))
    if fk_target:
        meta.append(("fk_target", fk_target))
    sym = ExtractedSymbol(
        file_path=ctx.file_path,
        symbol_key=col_key,
        kind_id=NodeKind.PG_COLUMN,
        language_id=LanguageKind.PYTHON,
        name=col_name,
        qualified_name=qname,
        signature=f"{col_name}: {ast.unparse(stmt.annotation)}",
        start_line=stmt.lineno,
        end_line=stmt.end_lineno or stmt.lineno,
        is_exported=not col_name.startswith("_"),
        metadata=tuple(meta),
    )
    edges.insert(
        0,
        orm_edge(
            ctx.file_path,
            ctx.cls_key,
            col_key,
            EdgeKind.CONTAINS,
            stmt.lineno,
            provenance_id=ProvenanceKind.STRUCTURAL,
        ),
    )
    return sym, edges


def _emit_constraint_col_refs(
    node: ast.Call, ckey: str, ctx: OrmTableContext, edges: list[ExtractedEdge]
) -> None:
    seen_cols: set[str] = set()
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id == "cls"
            and sub.attr not in seen_cols
        ):
            seen_cols.add(sub.attr)
            edges.append(
                orm_edge(
                    ctx.file_path,
                    ckey,
                    f"py:{ctx.cls_qname}.{sub.attr}",
                    EdgeKind.REFERENCES,
                    sub.lineno,
                )
            )


def _constraint_builder_leaf(node: ast.Call, aliases: dict[str, str]) -> str | None:
    dotted = attr_dotted(node.func)
    leaf = is_pgdorm_leaf(dotted, aliases, _CONSTRAINT_BUILDERS)
    if leaf is not None:
        return leaf
    return dotted if dotted is not None and dotted in _CONSTRAINT_BUILDERS else None


def extract_pg_constraints(
    method: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    ctx: OrmTableContext,
) -> tuple[list[ExtractedSymbol], list[ExtractedEdge]]:
    """Extract `Unique`/`Index`/`Check`/`Exclude` calls from `__constraints__`."""
    symbols: list[ExtractedSymbol] = []
    edges: list[ExtractedEdge] = []
    idx = 0
    for node in ast.walk(method):
        if not isinstance(node, ast.Call):
            continue
        if (leaf := _constraint_builder_leaf(node, ctx.aliases)) is None:
            continue
        idx += 1
        kind_lower = leaf.lower()
        cname = kw_str(node, "name") or f"{kind_lower}_{idx}"
        qname = f"{ctx.cls_qname}.{cname}"
        ckey = f"py:{qname}"
        symbols.append(
            ExtractedSymbol(
                file_path=ctx.file_path,
                symbol_key=ckey,
                kind_id=NodeKind.PG_CONSTRAINT,
                language_id=LanguageKind.PYTHON,
                name=cname,
                qualified_name=qname,
                signature=ast.unparse(node),
                start_line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                metadata=(("constraint_kind", kind_lower),),
            )
        )
        edges.append(
            orm_edge(
                ctx.file_path,
                ctx.cls_key,
                ckey,
                EdgeKind.CONTAINS,
                node.lineno,
                provenance_id=ProvenanceKind.STRUCTURAL,
            )
        )
        _emit_constraint_col_refs(node, ckey, ctx, edges)
    return symbols, edges


def extract_registry_edges(
    stmt: ast.Assign | ast.AnnAssign,
    *,
    file_path: str,
    scope_key: str,
    aliases: dict[str, str],
    local_keys: dict[str, str],
) -> list[ExtractedEdge]:
    """Emit `REGISTERS_IN` edges for `Registry(TableA, TableB, ...)` definitions."""
    val = stmt.value
    if not isinstance(val, ast.Call):
        return []
    dotted = attr_dotted(val.func)
    if is_pgdorm_leaf(dotted, aliases, frozenset({"Registry"})) is None:
        return []
    reg_key = scope_key
    if isinstance(stmt, ast.Assign) and stmt.targets and isinstance(stmt.targets[0], ast.Name):
        reg_key = local_keys.get(stmt.targets[0].id, scope_key)
    elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        reg_key = local_keys.get(stmt.target.id, scope_key)
    edges: list[ExtractedEdge] = []
    for arg in val.args:
        if (arg_dot := attr_dotted(arg)) is None:
            continue
        tbl_key = resolve_target(arg_dot, aliases, local_keys)
        edges.append(
            orm_edge(file_path, tbl_key, reg_key, EdgeKind.REGISTERS_IN, val.lineno, confidence=85)
        )
    return edges
