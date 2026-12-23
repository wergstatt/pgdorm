"""JSON, full-text search, and whole-row scalar expression helpers."""

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import Literal
from uuid import UUID

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import LexemeWeight
from pgdorm.model._expr import (
    Expr,
    ExprArg,
    JsonObject,
    JsonValue,
    TableRef,
    _make_expr,
    _ModelDumpable,
    _resolve_rust_sp,
    _to_rust_arg,
    _unary_expr,
)
from pgdorm.model._fields import TableAlias
from pgdorm.model._schema._table import Table

_MAX_JSON_OBJECT_FIELDS = 50


# typing-boundary: json.dumps default hook accepts arbitrary Pydantic/dataclass/scalar values
def _json_default(obj: object) -> JsonValue:
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(
        obj,
        (
            UUID,
            Decimal,
            IPv4Address,
            IPv6Address,
            IPv4Interface,
            IPv6Interface,
            IPv4Network,
            IPv6Network,
        ),
    ):
        return str(obj)
    if isinstance(obj, Enum):
        val: object = obj.value
        return (
            val if val is None or isinstance(val, (bool, int, float, str)) else _json_default(val)
        )
    if isinstance(obj, _ModelDumpable):
        return obj.model_dump(mode="json")
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


# typing-boundary: accepts arbitrary Pydantic models, dataclasses, or JSON-serializable values
def dump_json(obj: object) -> str:
    """Serialize Python values to strict RFC 8259 JSON (rejecting NaN/Infinity, O8)."""
    if isinstance(obj, _ModelDumpable) or (is_dataclass(obj) and not isinstance(obj, type)):
        obj = _json_default(obj)
    return json.dumps(obj, default=_json_default, allow_nan=False)


def _json_object_rust(
    items: Sequence[tuple[str, ExprArg]],
    resolve_val: Callable[[ExprArg, RustExpr], RustExpr],
    rust_vals: Sequence[RustExpr],
) -> RustExpr:
    def _build_kv(
        slice_items: Sequence[tuple[str, ExprArg]], slice_vals: Sequence[RustExpr]
    ) -> list[RustExpr]:
        return [
            arg
            for (k, v), rv in zip(slice_items, slice_vals, strict=True)
            for arg in (RustExpr.param(k, "text"), resolve_val(v, rv))
        ]

    if len(items) <= _MAX_JSON_OBJECT_FIELDS:
        return RustExpr.func("json_build_object", _build_kv(items, rust_vals))
    chunks = [
        RustExpr.func(
            "jsonb_build_object",
            _build_kv(
                items[i : i + _MAX_JSON_OBJECT_FIELDS],
                rust_vals[i : i + _MAX_JSON_OBJECT_FIELDS],
            ),
        )
        for i in range(0, len(items), _MAX_JSON_OBJECT_FIELDS)
    ]
    acc = chunks[0]
    for nxt in chunks[1:]:
        acc = RustExpr.binary(acc, "||", nxt)
    return RustExpr.cast(acc, "json")


def json_object(**fields: ExprArg) -> Expr[JsonObject]:
    """Build a PostgreSQL `json_build_object(...)` expression, auto-chunking >50 fields."""
    items = list(fields.items())
    rust_vals = [_to_rust_arg(v) for _, v in items]
    return _make_expr(
        _json_object_rust(items, lambda _v, rv: rv, rust_vals),
        *(v for _, v in items),
        pg_type="json",
        recompile=lambda sp: _json_object_rust(
            items, lambda v, rv: _resolve_rust_sp(v, sp, rv), rust_vals
        ),
    )


def _fts_expr(fn: str, arg: ExprArg, config: str | None, pg_type: str = "tsquery") -> Expr[str]:
    rust_arg = _to_rust_arg(arg)
    prefix = (
        [RustExpr.cast(RustExpr.param(config, "text"), "regconfig")] if config is not None else []
    )
    return _make_expr(
        RustExpr.func(fn, [*prefix, rust_arg]),
        arg,
        pg_type=pg_type,
        recompile=lambda sp: RustExpr.func(fn, [*prefix, _resolve_rust_sp(arg, sp, rust_arg)]),
    )


_VALID_LEXEME_WEIGHTS: frozenset[str] = frozenset(w.value for w in LexemeWeight)


def to_tsvector(document: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("to_tsvector", document, config, pg_type="tsvector")


def setweight(
    vector: ExprArg,
    weight: LexemeWeight | Literal["A", "B", "C", "D"],
) -> Expr[str]:
    """Assign PostgreSQL FTS lexeme weight (`'A'`..`'D'`) to a `tsvector` expression."""
    raw_weight = weight.value if isinstance(weight, LexemeWeight) else weight
    if not isinstance(raw_weight, str) or raw_weight not in _VALID_LEXEME_WEIGHTS:
        raise ValueError(
            f"setweight() weight must be 'A', 'B', 'C', or 'D' (or LexemeWeight), got {weight!r}"
        )
    vec_r = _to_rust_arg(vector)
    weight_r = RustExpr.cast(RustExpr.param(raw_weight, "text"), '"char"')
    return _make_expr(
        RustExpr.func("setweight", [vec_r, weight_r]),
        vector,
        pg_type="tsvector",
        recompile=lambda sp: RustExpr.func(
            "setweight", [_resolve_rust_sp(vector, sp, vec_r), weight_r]
        ),
    )


def _concat_two_tsvectors(left: ExprArg, right: ExprArg) -> Expr[str]:
    l_r, r_r = _to_rust_arg(left), _to_rust_arg(right)
    return _make_expr(
        RustExpr.func("tsvector_concat", [l_r, r_r]),
        left,
        right,
        pg_type="tsvector",
        recompile=lambda sp: RustExpr.func(
            "tsvector_concat", [_resolve_rust_sp(left, sp, l_r), _resolve_rust_sp(right, sp, r_r)]
        ),
    )


def tsvector_concat(first: ExprArg, second: ExprArg, *rest: ExprArg) -> Expr[str]:
    """Concatenate two or more `tsvector` expressions via `tsvector_concat(...)`."""
    acc = _concat_two_tsvectors(first, second)
    for nxt in rest:
        acc = _concat_two_tsvectors(acc, nxt)
    return acc


def to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("to_tsquery", query, config)


def plainto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("plainto_tsquery", query, config)


def phraseto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("phraseto_tsquery", query, config)


def websearch_to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("websearch_to_tsquery", query, config)


def _ts_rank_expr(fn: str, vector: ExprArg, query: ExprArg) -> Expr[float]:
    vec_r, q_r = _to_rust_arg(vector), _to_rust_arg(query)
    return _make_expr(
        RustExpr.func(fn, [vec_r, q_r]),
        vector,
        query,
        pg_type="float4",
        recompile=lambda sp: RustExpr.func(
            fn, [_resolve_rust_sp(vector, sp, vec_r), _resolve_rust_sp(query, sp, q_r)]
        ),
    )


def ts_rank(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return _ts_rank_expr("ts_rank", vector, query)


def ts_rank_cd(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return _ts_rank_expr("ts_rank_cd", vector, query)


def _table_qualifier(target: TableRef) -> str:
    alias: object = getattr(target, "__pg_alias__", None)
    return alias if isinstance(alias, str) else target.__pg_table__


def _whole_row_func(
    fn: str, target: type[Table] | TableAlias | ExprArg, pg_type: str
) -> Expr[JsonValue]:
    if (isinstance(target, type) and issubclass(target, Table)) or isinstance(target, TableAlias):
        return Expr(
            RustExpr.func(fn, [RustExpr.table_row(_table_qualifier(target))]), pg_type=pg_type
        )
    rust_arg = _to_rust_arg(target)
    return _unary_expr(lambda r: RustExpr.func(fn, [r]), target, rust_arg, pg_type=pg_type)


def table_row(target: TableRef) -> Expr[JsonObject]:
    """Emit a PostgreSQL whole-row composite reference (`"table_or_alias"`)."""
    return Expr(RustExpr.table_row(_table_qualifier(target)))


def row_to_json(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonObject]:
    """Emit PostgreSQL `row_to_json("table")` or `row_to_json(expr)`."""
    # typing-boundary: row_to_json returns a JSON object expression
    return _whole_row_func("row_to_json", target, "json")  # ty: ignore[invalid-explicit-return]


def to_jsonb(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonValue]:
    """Emit PostgreSQL `to_jsonb("table")` or `to_jsonb(expr)`."""
    return _whole_row_func("to_jsonb", target, "jsonb")
