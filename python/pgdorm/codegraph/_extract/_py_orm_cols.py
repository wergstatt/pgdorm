"""Pure-stdlib pgdorm ORM column extractor: types, FKs, hatches, and `comment=` metadata."""

import ast

from pgdorm.codegraph._extract._py_orm_enrich import (
    OrmTableContext,
    _is_enabled_expr,
    _kw_bool,
    _kw_value,
    attr_dotted,
    is_pgdorm_leaf,
    kw_str,
    orm_edge,
    resolve_target,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
    ProvenanceKind,
)

__all__ = ["extract_pg_column"]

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


def _build_column_meta(
    *,
    sql_type: str,
    is_pk: bool,
    is_fk: bool,
    is_unique: bool,
    is_nullable: bool,
    fk_target: str,
    comment: str,
) -> tuple[tuple[str, str | int | bool], ...]:
    meta: list[tuple[str, str | int | bool]] = [("sql_type", sql_type)]
    for flag, on in (
        ("is_pk", is_pk),
        ("is_fk", is_fk),
        ("is_unique", is_unique),
        ("is_nullable", is_nullable),
    ):
        if on:
            meta.append((flag, True))
    if fk_target:
        meta.append(("fk_target", fk_target))
    if comment:
        meta.append(("comment", comment))
    return tuple(meta)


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
    comment = kw_str(call, "comment") if call is not None else ""
    meta = _build_column_meta(
        sql_type=sql_type,
        is_pk=is_pk,
        is_fk=is_fk,
        is_unique=is_unique,
        is_nullable=is_nullable,
        fk_target=fk_target,
        comment=comment,
    )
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
        metadata=meta,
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
