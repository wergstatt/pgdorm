"""Full-Text Search, JSON object, whole-row, and PEP 750 template expression builders."""

from enum import Enum
from string.templatelib import Interpolation, Template

from pgdorm.enums import LexemeWeight
from pgdorm.model._expr._ast import (
    BinaryOpNode,
    CastNode,
    ExprNode,
    FuncNode,
    LitNode,
    TableRowNode,
)
from pgdorm.model._expr._expr import Expr, ExprBase, ValueExpr
from pgdorm.model._expr._expr_arith import reject_setting, to_expr_node
from pgdorm.model._expr._pg_markers import JsonObject
from pgdorm.model._expr._setting import ParamRef, SlotBinder, UntypedParamRef
from pgdorm.model._expr._table_meta import try_table_meta
from pgdorm.model._expr._types import infer_scalar_pg_type

type _FtsText = str | ValueExpr[str | None] | ExprBase | UntypedParamRef
type _FtsConfig = str | ExprBase


def _encode_json_kv_pairs(
    pairs: list[tuple[str, object]],
) -> tuple[tuple[ExprNode, ...], tuple[tuple[str, SlotBinder], ...]]:
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for k, v in pairs:
        nodes.append(LitNode(value=k, pg_type="text"))
        vn, b = to_expr_node(v)
        nodes.append(vn)
        binders.extend(b)
    return tuple(nodes), tuple(binders)


def json_object(**fields: object) -> Expr[JsonObject]:
    if not fields:
        return Expr(FuncNode(name="json_build_object", args=()), pg_type="json")
    pairs = list(fields.items())
    if len(pairs) <= 50:
        nodes, binders = _encode_json_kv_pairs(pairs)
        return Expr(
            FuncNode(name="json_build_object", args=nodes), pg_type="json", slot_binders=binders
        )
    chunks: list[ExprNode] = []
    all_binders: list[tuple[str, SlotBinder]] = []
    for i in range(0, len(pairs), 50):
        nodes, binders = _encode_json_kv_pairs(pairs[i : i + 50])
        chunks.append(FuncNode(name="jsonb_build_object", args=nodes))
        all_binders.extend(binders)
    acc = chunks[0]
    for ch in chunks[1:]:
        acc = BinaryOpNode(op="||", left=acc, right=ch)
    return Expr(CastNode(expr=acc, pg_type="json"), pg_type="json", slot_binders=tuple(all_binders))


def _fts_config_arg(config: str | ExprBase) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    n, b = to_expr_node(config, expected_pg_type="text")
    return CastNode(expr=n, pg_type="regconfig"), b


def to_tsvector(
    first: _FtsText,
    second: _FtsText | None = None,
    *,
    config: _FtsConfig | None = None,
) -> Expr[str]:
    if second is not None:
        if config is not None:
            raise TypeError("to_tsvector() received both positional config and keyword config=")
        if not isinstance(first, (str, ExprBase)):
            raise TypeError(f"to_tsvector() config must be str or Expr, got {type(first).__name__}")
        config = first
        expr = second
    else:
        expr = first
    en, b1 = to_expr_node(expr, expected_pg_type="text")
    if config is not None:
        cn, b2 = _fts_config_arg(config)
        return Expr(
            FuncNode(name="to_tsvector", args=(cn, en)), pg_type="tsvector", slot_binders=(*b2, *b1)
        )
    return Expr(FuncNode(name="to_tsvector", args=(en,)), pg_type="tsvector", slot_binders=b1)


def _tsquery_call(
    fn_name: str,
    first: object,
    second: object = None,
    *,
    config: str | ExprBase | None = None,
) -> Expr[str]:
    if second is not None:
        if config is not None:
            raise TypeError(f"{fn_name}() received both positional config and keyword config=")
        if not isinstance(first, (str, ExprBase)):
            raise TypeError(f"{fn_name}() config must be str or Expr, got {type(first).__name__}")
        config = first
        text = second
    else:
        text = first
    tn, b1 = to_expr_node(text, expected_pg_type="text")
    if config is not None:
        cn, b2 = _fts_config_arg(config)
        return Expr(
            FuncNode(name=fn_name, args=(cn, tn)), pg_type="tsquery", slot_binders=(*b2, *b1)
        )
    return Expr(FuncNode(name=fn_name, args=(tn,)), pg_type="tsquery", slot_binders=b1)


def to_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]:
    return _tsquery_call("to_tsquery", first, second, config=config)


def plainto_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]:
    return _tsquery_call("plainto_tsquery", first, second, config=config)


def phraseto_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]:
    return _tsquery_call("phraseto_tsquery", first, second, config=config)


def websearch_to_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]:
    return _tsquery_call("websearch_to_tsquery", first, second, config=config)


def ts_headline(
    document: _FtsText,
    query: _FtsText,
    *,
    config: _FtsConfig | None = None,
    options: _FtsConfig | None = None,
) -> Expr[str]:
    dn, b1 = to_expr_node(document, expected_pg_type="text")
    qn, b2 = to_expr_node(query, expected_pg_type="tsquery")
    args: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    if config is not None:
        cn, bc = _fts_config_arg(config)
        args.append(cn)
        binders.extend(bc)
    args.extend((dn, qn))
    binders.extend((*b1, *b2))
    if options is not None:
        on, bo = to_expr_node(options, expected_pg_type="text")
        args.append(on)
        binders.extend(bo)
    return Expr(
        FuncNode(name="ts_headline", args=tuple(args)), pg_type="text", slot_binders=tuple(binders)
    )


def ts_rank(vector: _FtsText, query: _FtsText) -> Expr[float]:
    vn, b1 = to_expr_node(vector, expected_pg_type="tsvector")
    qn, b2 = to_expr_node(query, expected_pg_type="tsquery")
    return Expr(FuncNode(name="ts_rank", args=(vn, qn)), pg_type="float4", slot_binders=(*b1, *b2))


def ts_rank_cd(vector: _FtsText, query: _FtsText) -> Expr[float]:
    vn, b1 = to_expr_node(vector, expected_pg_type="tsvector")
    qn, b2 = to_expr_node(query, expected_pg_type="tsquery")
    return Expr(
        FuncNode(name="ts_rank_cd", args=(vn, qn)), pg_type="float4", slot_binders=(*b1, *b2)
    )


def setweight(vector: _FtsText, weight: LexemeWeight | str) -> Expr[str]:
    if not isinstance(weight, str) or weight not in ("A", "B", "C", "D"):
        raise ValueError(
            "setweight() weight must be one of 'A', 'B', 'C', 'D' (or LexemeWeight), "
            f"got {weight!r}"
        )
    vn, b = to_expr_node(vector, expected_pg_type="tsvector")
    w_node = CastNode(expr=LitNode(value=str(weight), pg_type="text"), pg_type="char")
    return Expr(FuncNode(name="setweight", args=(vn, w_node)), pg_type="tsvector", slot_binders=b)


def tsvector_concat(*vectors: _FtsText) -> Expr[str]:
    if len(vectors) < 2:
        raise ValueError("tsvector_concat() requires at least 2 tsvector expressions.")
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for v in vectors:
        n, b = to_expr_node(v, expected_pg_type="tsvector")
        nodes.append(n)
        binders.extend(b)
    acc = FuncNode(name="tsvector_concat", args=(nodes[0], nodes[1]))
    for nxt in nodes[2:]:
        acc = FuncNode(name="tsvector_concat", args=(acc, nxt))
    return Expr(acc, pg_type="tsvector", slot_binders=tuple(binders))


def _coerce_row_or_expr(target: object) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    if isinstance(target, ExprBase):
        return to_expr_node(target)
    meta = try_table_meta(target)
    if meta is not None:
        if meta.alias is not None:
            return TableRowNode(table=meta.alias), ()
        if meta.table:
            return TableRowNode(table=meta.table, schema=meta.schema), ()
    return to_expr_node(target)


def row_to_json(target: object) -> Expr[JsonObject]:
    n, b = _coerce_row_or_expr(target)
    return Expr(FuncNode(name="row_to_json", args=(n,)), pg_type="json", slot_binders=b)


def to_jsonb(target: object) -> Expr[JsonObject]:
    n, b = _coerce_row_or_expr(target)
    return Expr(FuncNode(name="to_jsonb", args=(n,)), pg_type="jsonb", slot_binders=b)


def _encode_template_interp(
    item: Interpolation,
) -> tuple[ExprNode, tuple[tuple[str, SlotBinder], ...]]:
    if item.conversion or item.format_spec:
        raise ValueError("Template interpolations do not support format specs or conversions.")
    val = item.value
    reject_setting(val)
    if isinstance(val, (ExprBase, ParamRef)):
        return to_expr_node(val)
    if val is None or isinstance(val, (str, int, float, bool, Enum)):
        raw = val.value if isinstance(val, Enum) else val
        return LitNode(value=raw, pg_type=infer_scalar_pg_type(raw) or "text"), ()
    raise TypeError(
        f"concat_template() interpolations must be Col, Expr, ParamRef, or scalar, "
        f"got {type(val).__name__}"
    )


def concat_template(template: Template) -> Expr[str]:
    if not isinstance(template, Template):
        raise TypeError(
            f"concat_template() requires a PEP 750 t-string Template, got {type(template).__name__}"
        )
    args: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for item in template:
        if isinstance(item, str):
            args.append(LitNode(value=item, pg_type="text"))
        else:
            n, b = _encode_template_interp(item)
            args.append(n)
            binders.extend(b)
    if not args:
        args.append(LitNode(value="", pg_type="text"))
    return Expr(
        FuncNode(name="concat", args=tuple(args)), pg_type="text", slot_binders=tuple(binders)
    )


__all__ = [
    "concat_template",
    "json_object",
    "phraseto_tsquery",
    "plainto_tsquery",
    "row_to_json",
    "setweight",
    "to_jsonb",
    "to_tsquery",
    "to_tsvector",
    "ts_headline",
    "ts_rank",
    "ts_rank_cd",
    "tsvector_concat",
    "websearch_to_tsquery",
]
